"""Rule envelopes for RPH-P Minimal V1.0.

All chemistry knowledge lives in YAML rule files under ``minimal/rules/``;
the *executors* are family-agnostic.  This module freezes the envelope that a
rule file must expose and the version/hash bookkeeping that every artifact
carries:

.. code-block:: yaml

    schema_version: rph_p_rule.v1
    rule_id: nitrone_3_2_direct
    version: 1.0.0
    kind: core            # core | transform | dissipation
    family: nitrone_3_2   # free descriptor, e.g. oxyallyl_4_3 / activation
    description: ...
    content:              # family-specific body, owned by the chemistry author
      ...

``content_hash`` is the sha256 of the canonical JSON of the envelope minus
``path``/``description`` provenance, so editing a rule changes every artifact
that used it (``rules`` blocks in graphs/specs) while comments do not.

Rule files are loaded through :func:`load_rule_document` / :func:`load_rule_dir`;
workstreams must not parse YAML directly so that version/hash semantics stay
identical across the six tools.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping

import yaml

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import models

RULE_KINDS = ("core", "transform", "dissipation")

_HASH_EXCLUDE = ("path", "description", "notes")


def rule_content_hash(envelope: Mapping[str, Any]) -> str:
    """Content hash of a rule envelope (identity fields + body)."""

    payload = {
        key: envelope.get(key)
        for key in ("schema_version", "rule_id", "version", "kind", "family", "content")
    }
    return models.canonical_hash(payload, exclude=_HASH_EXCLUDE)


def rule_document(
    *,
    rule_id: str,
    version: str,
    kind: str,
    family: str,
    content: Mapping[str, Any] | None = None,
    description: str = "",
    path: str = "",
) -> dict[str, Any]:
    """Build a normalized rule document (usually from YAML)."""

    if kind not in RULE_KINDS:
        raise contracts.ContractError(f"rule {rule_id!r} has unknown kind {kind!r}")
    envelope: dict[str, Any] = {
        "schema_version": models.SCHEMA_RULE,
        "rule_id": str(rule_id),
        "version": str(version),
        "kind": str(kind),
        "family": str(family),
        "description": str(description),
        "content": dict(content or {}),
        "path": str(path),
    }
    envelope["content_hash"] = rule_content_hash(envelope)
    return envelope


def load_rule_document(path: Path | str) -> dict[str, Any]:
    """Load and normalize one YAML rule file."""

    source = Path(path)
    try:
        payload = yaml.safe_load(source.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise contracts.ContractError(f"rule file not found: {source}") from exc
    except (OSError, yaml.YAMLError) as exc:
        raise contracts.ContractError(f"failed to read rule file {source}: {exc}") from exc
    contracts.require_mapping(payload, f"rule file {source}")
    contracts.validate_schema_version(payload, models.SCHEMA_RULE, label=f"rule file {source}")
    contracts.require_keys(
        payload,
        ("rule_id", "version", "kind", "family", "content"),
        label=f"rule file {source}",
    )
    raw_content = payload["content"]
    contracts.require_mapping(raw_content, f"rule file {source}.content")
    return rule_document(
        rule_id=str(payload["rule_id"]),
        version=str(payload["version"]),
        kind=str(payload["kind"]),
        family=str(payload["family"]),
        content=raw_content,
        description=str(payload.get("description") or ""),
        path=str(source),
    )


def load_rule_dir(directory: Path | str, *, kind: str | None = None) -> list[dict[str, Any]]:
    """Load every ``*.yaml`` rule file in ``directory`` (sorted by rule id)."""

    root = Path(directory)
    if not root.is_dir():
        return []
    documents: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.yaml")):
        document = load_rule_document(path)
        if kind is not None and document["kind"] != kind:
            continue
        documents.append(document)
    return sorted(documents, key=lambda item: item["rule_id"])


def rule_ref(document: Mapping[str, Any]) -> dict[str, Any]:
    """Project a rule document to the ``rules`` entry stored in artifacts."""

    return {
        "rule_id": str(document.get("rule_id", "")),
        "version": str(document.get("version", "")),
        "content_hash": str(document.get("content_hash", "")),
        "kind": str(document.get("kind", "")),
        "family": str(document.get("family", "")),
    }


def rule_refs(documents: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for document in documents:
        ref = rule_ref(document)
        key = f"{ref['rule_id']}@{ref['version']}"
        if key in seen:
            continue
        seen.add(key)
        refs.append(ref)
    return sorted(refs, key=lambda item: (item["kind"], item["rule_id"]))


def find_rule(documents: Iterable[Mapping[str, Any]], rule_id: str) -> dict[str, Any] | None:
    for document in documents:
        if str(document.get("rule_id", "")) == str(rule_id):
            return dict(document)
    return None


def default_rules_dir() -> Path:
    return Path(__file__).resolve().parent / "rules"


__all__ = [
    "RULE_KINDS",
    "default_rules_dir",
    "find_rule",
    "load_rule_dir",
    "load_rule_document",
    "rule_content_hash",
    "rule_document",
    "rule_ref",
    "rule_refs",
]
