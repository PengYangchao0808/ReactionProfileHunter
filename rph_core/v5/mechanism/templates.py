"""Reaction-mechanism templates for V5 graph compilation.

The authoritative template parameters live in ``config/mechanism_templates.yaml``
(shared with V4 S0).  This module only *reads* that file and adds the V5-local
[3+2] rule: a classic concerted 1,3-dipolar cycloaddition step must create
exactly two new sigma bonds.  Other templates have no fixed "new bonds per
step" rule in stage 1 and therefore accept a variable number of bond edits
(``bond_edits_per_step = None``).

Nothing here is hardcoded chemistry: the template body comes from the YAML.
Only the V5 rule id and the local "two new sigma bonds" rule documented in the
V5 plan section 4 are attached by name.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from rph_core.v5 import contracts

logger = logging.getLogger(__name__)

#: Repository-relative location of the shared mechanism template file.
DEFAULT_TEMPLATE_RELPATH = Path("config") / "mechanism_templates.yaml"

#: V5 local rules keyed by template name.  A template absent from this mapping
#: has no fixed per-step bond-edit count.
LOCAL_RULES: dict[str, dict[str, Any]] = {
    "[3+2]": {
        "rule_id": "nitrone_3_2_two_sigma_bonds",
        "bond_edits_per_step": 2,
        # Full expected edit signature of one concerted cycloaddition step.
        # ``bond_edits_per_step`` only constrains the formed bonds; the mapper
        # additionally needs to know that a break is *not* part of the step and
        # that the two pi bonds become sigma bonds.  Without this, a mapping
        # that breaks one bond instead of changing two bond orders is cheaper
        # by the raw bond-change count and would be chosen (see the mapper
        # docstring).
        "expected_edit_signature": {"form": 2, "break": 0, "change_order": 2},
        "description": "Concerted 1,3-dipolar cycloaddition forms exactly two new sigma bonds.",
    },
}


@dataclass(frozen=True)
class MechanismTemplate:
    """Normalized mechanism template used by :mod:`.compile`."""

    name: str
    display_name: str
    full_name: str
    intermediate: str | None
    steps: int
    steps_description: tuple[Mapping[str, Any], ...]
    scan: Mapping[str, Any]
    rule_id: str | None = None
    bond_edits_per_step: int | None = None
    expected_edit_signature: Mapping[str, int] | None = None

    def to_graph_payload(self) -> dict[str, Any]:
        """Return the JSON ``template`` block embedded in the reaction graph."""

        return {
            "name": self.name,
            "rule_id": self.rule_id,
            "steps": int(self.steps),
            "bond_edits_per_step": self.bond_edits_per_step,
        }


def repo_root() -> Path:
    """Return the repository root inferred from this module's location."""

    return Path(__file__).resolve().parents[3]


def default_templates_path() -> Path:
    return repo_root() / DEFAULT_TEMPLATE_RELPATH


def load_templates(path: Path | str | None = None) -> dict[str, MechanismTemplate]:
    """Load all mechanism templates from ``config/mechanism_templates.yaml``."""

    source = Path(path) if path is not None else default_templates_path()
    if not source.is_file():
        raise contracts.ContractError(f"mechanism template file not found: {source}")
    try:
        payload = yaml.safe_load(source.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:  # pragma: no cover - corrupt checkout
        raise contracts.ContractError(f"failed to read mechanism templates {source}: {exc}") from exc
    if not isinstance(payload, Mapping) or not isinstance(payload.get("mechanisms"), Mapping):
        raise contracts.ContractError(f"{source} has no 'mechanisms' mapping")
    result: dict[str, MechanismTemplate] = {}
    for raw_name, raw_body in payload["mechanisms"].items():
        if not isinstance(raw_body, Mapping):
            raise contracts.ContractError(f"mechanism {raw_name!r} must be a mapping")
        result[str(raw_name)] = template_from_mapping(raw_body, default_name=str(raw_name))
    return result


def load_template(name: str, path: Path | str | None = None) -> MechanismTemplate:
    """Return one named template; raise :class:`ContractError` when unknown."""

    templates = load_templates(path)
    try:
        return templates[str(name)]
    except KeyError as exc:
        raise contracts.ContractError(
            f"unknown mechanism template {name!r}; available: {sorted(templates)}"
        ) from exc


def template_from_mapping(
    payload: Mapping[str, Any],
    *,
    default_name: str | None = None,
) -> MechanismTemplate:
    """Normalize a raw template mapping (YAML body or caller-supplied JSON)."""

    contracts.require_mapping(payload, "mechanism template")
    # In the shared YAML the mapping *key* is the canonical template id (e.g.
    # "[3+2]") while the body's "name" is the human-readable display name.
    # Callers supplying an inline mapping without a canonical key get the body
    # name as the canonical id.
    name = str(default_name or payload.get("name") or "").strip()
    if not name:
        raise contracts.ContractError("mechanism template mapping needs a 'name'")
    local_rule = LOCAL_RULES.get(name, {})
    raw_steps = payload.get("steps", 1)
    try:
        steps = int(raw_steps)
    except (TypeError, ValueError) as exc:
        raise contracts.ContractError(f"mechanism template {name!r} has invalid 'steps'") from exc
    if steps < 1:
        raise contracts.ContractError(f"mechanism template {name!r} must declare at least one step")

    rule_id = payload.get("rule_id", local_rule.get("rule_id"))
    raw_per_step = payload.get("bond_edits_per_step", local_rule.get("bond_edits_per_step"))
    if raw_per_step is None:
        bond_edits_per_step: int | None = None
    else:
        try:
            bond_edits_per_step = int(raw_per_step)
        except (TypeError, ValueError) as exc:
            raise contracts.ContractError(
                f"mechanism template {name!r} has invalid 'bond_edits_per_step'"
            ) from exc
        if bond_edits_per_step < 1:
            raise contracts.ContractError(
                f"mechanism template {name!r} bond_edits_per_step must be positive"
            )

    raw_descriptions = payload.get("steps_description") or ()
    if isinstance(raw_descriptions, (str, bytes)) or not isinstance(raw_descriptions, (list, tuple)):
        raise contracts.ContractError(f"mechanism template {name!r} has invalid 'steps_description'")
    descriptions = tuple(
        dict(item) for item in raw_descriptions if isinstance(item, Mapping)
    )
    raw_scan = payload.get("scan")
    scan: Mapping[str, Any] = dict(raw_scan) if isinstance(raw_scan, Mapping) else {}

    raw_signature = payload.get("expected_edit_signature", local_rule.get("expected_edit_signature"))
    expected_edit_signature: dict[str, int] | None = None
    if raw_signature is not None:
        if not isinstance(raw_signature, Mapping):
            raise contracts.ContractError(
                f"mechanism template {name!r} has invalid 'expected_edit_signature'"
            )
        expected_edit_signature = {}
        for key, value in raw_signature.items():
            operation = str(key).strip()
            if operation not in ("form", "break", "change_order"):
                raise contracts.ContractError(
                    f"mechanism template {name!r} expected_edit_signature has unknown op {operation!r}"
                )
            try:
                count = int(value)
            except (TypeError, ValueError) as exc:
                raise contracts.ContractError(
                    f"mechanism template {name!r} expected_edit_signature[{operation!r}] is not an integer"
                ) from exc
            if count < 0:
                raise contracts.ContractError(
                    f"mechanism template {name!r} expected_edit_signature[{operation!r}] must be >= 0"
                )
            expected_edit_signature[operation] = count

    return MechanismTemplate(
        name=name,
        display_name=str(payload.get("name_display") or payload.get("display_name") or name),
        full_name=str(payload.get("full_name") or name),
        intermediate=_optional_str(payload.get("intermediate")),
        steps=steps,
        steps_description=descriptions,
        scan=scan,
        rule_id=_optional_str(rule_id),
        bond_edits_per_step=bond_edits_per_step,
        expected_edit_signature=expected_edit_signature,
    )


def resolve_template(value: str | Mapping[str, Any], path: Path | str | None = None) -> MechanismTemplate:
    """Resolve a template argument (name, path or inline mapping) to a template."""

    if isinstance(value, Mapping):
        return template_from_mapping(value)
    text = str(value).strip()
    if not text:
        raise contracts.ContractError("template must be a non-empty name or mapping")
    if _looks_like_path(text):
        candidate = Path(text)
        if candidate.is_file():
            payload = _read_template_file(candidate)
            return template_from_mapping(payload, default_name=candidate.stem)
    return load_template(text, path)


def _read_template_file(path: Path) -> Mapping[str, Any]:
    suffix = path.suffix.lower()
    if suffix == ".json":
        payload = contracts.read_json(path)
    else:
        try:
            payload = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise contracts.ContractError(f"failed to read template file {path}: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise contracts.ContractError(f"template file {path} must contain a JSON/YAML object")
    # Accept either a bare template body or {"mechanisms": {name: body}}.
    mechanisms = payload.get("mechanisms")
    if isinstance(mechanisms, Mapping) and len(mechanisms) == 1:
        body = next(iter(mechanisms.values()))
        if isinstance(body, Mapping):
            return body
    return payload


def _looks_like_path(text: str) -> bool:
    if any(separator in text for separator in ("\\", "/")):
        return True
    return Path(text).suffix.lower() in (".json", ".yaml", ".yml")


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


__all__ = [
    "DEFAULT_TEMPLATE_RELPATH",
    "LOCAL_RULES",
    "MechanismTemplate",
    "default_templates_path",
    "load_template",
    "load_templates",
    "repo_root",
    "resolve_template",
    "template_from_mapping",
]
