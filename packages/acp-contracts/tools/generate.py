#!/usr/bin/env python
"""Deterministic generator: JSON Schema (subset) -> ``acp_contracts/models.py`` (Pydantic v2).

Dev-time tool (standard library only; ``datamodel-code-generator`` is neither
used nor needed).  Run it from anywhere::

    python packages/acp-contracts/tools/generate.py            # rewrite acp_contracts/models.py
    python packages/acp-contracts/tools/generate.py --check    # exit 1 when the committed file differs
    python packages/acp-contracts/tools/generate.py --out DIR  # write DIR/models.py instead

The output is a pure function of the schema files in ``RPH/contracts/schemas``
and of the crosswalk document: no time stamps, no absolute paths, LF newlines.
The zero-diff test regenerates into a temporary directory and compares bytes.

Supported JSON Schema subset (draft 2020-12).  Anything else raises
``UnsupportedSchema`` instead of being silently approximated:

* ``type`` object / array / string / integer / number / boolean / null (also as
  a list; ``null`` makes the value nullable);
* ``properties`` / ``required`` / ``additionalProperties`` (boolean, or a schema
  for an object without declared properties);
* ``items``, ``minItems``, ``maxItems``, ``uniqueItems``;
* ``enum``, ``const``, ``pattern``, ``minLength`` / ``maxLength``,
  ``minimum`` / ``maximum`` / ``exclusiveMinimum`` / ``exclusiveMaximum``,
  ``format: date-time`` (asserted);
* local ``$ref`` (``#/$defs/Name``) and ``anyOf`` / ``oneOf`` / ``allOf`` / ``not``;
* ``allOf`` members with ``if`` / ``then`` / ``else`` and unconditional
  ``allOf`` assertions carrying ``x-rule-id``: they become a Pydantic
  ``model_validator`` that checks the model as plain data, so the generated
  condition IS the JSON Schema condition;
* the array extensions ``x-unique-by`` (unique by key fields) and
  ``x-sequence-index`` (an integer field equals the index) and the object
  extension ``x-equal-fields`` (two dotted paths must be equal).  TypeScript
  gets these as documentation only.

Pydantic mapping notes: ``additionalProperties: false`` becomes
``extra="forbid"`` (else ``extra="allow"``); an optional non-nullable property
is ``field: T = None`` (absent is None, an explicit null is rejected, as JSON
Schema requires); scalars are strict, see ``acp_contracts/_schema_runtime.py``.
An object schema with declared properties becomes a model of its own; it is
named after its ``$defs`` key, its ``title``, or ``<Owner><Field>``.  Field
descriptions stay in the schemas (``--field-descriptions`` adds them).

The same module holds :func:`check_schema_structure`, the small structural
metaschema checker used by the tests (the ``jsonschema`` package is not
installed and nothing is fetched).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

PACKAGE_DIR = Path(__file__).resolve().parents[1]  # packages/acp-contracts: the distribution project
RPH_ROOT = Path(__file__).resolve().parents[3]  # the repository root (checkout layout)
PACKAGE_PYTHON_DIR = RPH_ROOT / "acp_contracts"  # the import package lives at the repository root
CONTRACTS_DIR = RPH_ROOT / "contracts"
SCHEMA_DIR = CONTRACTS_DIR / "schemas"
CROSSWALK_PATH = CONTRACTS_DIR / "crosswalk" / "legacy-status-crosswalk.v1.json"
OUTPUT = PACKAGE_PYTHON_DIR / "models.py"

META_SCHEMA = "https://json-schema.org/draft/2020-12/schema"
EXTRA_POLICIES = ("allow", "forbid", "extensions")
IDENTIFIER = re.compile(r"^[A-Z][A-Za-z0-9]*$")
SNAKE_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]*$")
LOCAL_REF = re.compile(r"^#/\$defs/([A-Z][A-Za-z0-9]*)$")
TYPES = ("object", "array", "string", "integer", "number", "boolean", "null")
ANNOTATIONS = ("title", "description", "$comment", "default", "examples", "deprecated")

#: Keywords this generator understands (annotations included).
KNOWN_KEYWORDS = frozenset(
    {
        "$schema", "$id", "$defs", "$ref", *ANNOTATIONS,
        "x-schema-id", "x-draft", "x-extra-fields", "x-rule-id", "x-unique-by", "x-sequence-index", "x-equal-fields",
        "type", "enum", "const", "properties", "required", "additionalProperties", "items", "minItems", "maxItems",
        "uniqueItems", "pattern", "minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
        "format", "anyOf", "oneOf", "allOf", "not", "if", "then", "else",
    }
)


class UnsupportedSchema(Exception):
    """The schema uses a construct outside the supported subset."""


# ---------------------------------------------------------------------------
# loading and structural checking
# ---------------------------------------------------------------------------


def schema_files() -> list[Path]:
    return sorted(SCHEMA_DIR.glob("*.schema.json"))


def schema_id_of(file_name: str) -> str:
    return file_name[: -len(".schema.json")]


def sha256_file(path: Path) -> str:
    """SHA-256 of the LF-normalised text of a source file.

    Line endings are normalised so the digest (and therefore the generated
    header) does not change when git re-checks the schemas with CRLF.
    """

    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def load_schemas() -> list[tuple[str, dict[str, Any]]]:
    """Return ``[(schema file name, parsed document), ...]`` in file-name order."""

    loaded: list[tuple[str, dict[str, Any]]] = []
    for path in schema_files():
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise UnsupportedSchema(f"{path.name}: the schema must be a JSON object")
        loaded.append((path.name, document))
    return loaded


def check_schema_structure(document: dict[str, Any], name: str) -> list[str]:
    """Structural metaschema check with a small own checker (``jsonschema`` is not installed).

    Returns the list of problems (empty when the document is well-formed).  This
    is NOT a validation against the official 2020-12 metaschema: it checks that
    every keyword is known and well shaped, that local references resolve, that
    ``required`` names declared properties and that length / numeric bounds are
    consistent.
    """

    problems: list[str] = []

    def fail(where: str, message: str) -> None:
        problems.append(f"{name}{where}: {message}")

    def check(node: Any, where: str) -> None:
        if not isinstance(node, dict):
            fail(where, "a schema must be a JSON object")
            return
        unknown = sorted(set(node) - KNOWN_KEYWORDS)
        if unknown:
            fail(where, f"unsupported keywords {unknown}")
        if where == "$":
            if node.get("$schema") != META_SCHEMA:
                fail(where, "$schema must be the draft 2020-12 identifier")
            if not isinstance(node.get("$id"), str) or not node["$id"]:
                fail(where, "$id must be a non-empty string")
            if not isinstance(node.get("title"), str) or not IDENTIFIER.match(node["title"]):
                fail(where, "title must be a PascalCase identifier")
            if node.get("x-schema-id") != schema_id_of(name):
                fail(where, f"x-schema-id must be {schema_id_of(name)!r}")
            if node.get("x-extra-fields") not in EXTRA_POLICIES:
                fail(where, f"x-extra-fields must be one of {EXTRA_POLICIES}")
            if not isinstance(node.get("description"), str):
                fail(where, "the root schema needs a description")
        if "$ref" in node:
            match = LOCAL_REF.match(str(node["$ref"]))
            definitions = document.get("$defs")
            if not match:
                fail(where, "only a local $ref (#/$defs/Name) is supported")
            elif not isinstance(definitions, dict) or match.group(1) not in definitions:
                fail(where, f"$ref target {node['$ref']!r} is not defined in $defs")
            siblings = sorted(set(node) - {"$ref", *ANNOTATIONS})
            if siblings:
                fail(where, f"$ref with sibling keywords {siblings} is not supported")
        if "type" in node:
            declared = node["type"] if isinstance(node["type"], list) else [node["type"]]
            if not declared or any(item not in TYPES for item in declared):
                fail(where, f"invalid type {node['type']!r}")
        if "enum" in node:
            values = node["enum"]
            if (
                not isinstance(values, list)
                or not values
                or len({repr(item) for item in values}) != len(values)
                or any(isinstance(item, (dict, list)) for item in values)
            ):
                fail(where, "enum must be a non-empty list of unique scalar values")
        if "const" in node and isinstance(node["const"], (dict, list)):
            fail(where, "const must be a scalar")
        if "properties" in node:
            if not isinstance(node["properties"], dict):
                fail(where, "properties must be an object")
            else:
                for key, sub in node["properties"].items():
                    if not SNAKE_IDENTIFIER.match(key):
                        fail(f"{where}.properties.{key}", "property names must be snake_case")
                    check(sub, f"{where}.properties.{key}")
        for list_keyword in ("required", "x-unique-by"):
            if list_keyword in node:
                values = node[list_keyword]
                if not isinstance(values, list) or not values or any(not isinstance(v, str) for v in values):
                    fail(where, f"{list_keyword} must be a non-empty list of strings")
        if isinstance(node.get("required"), list) and isinstance(node.get("properties"), dict):
            for key in node["required"]:
                if key not in node["properties"]:
                    fail(where, f"required field {key!r} is not declared in properties")
        if "additionalProperties" in node:
            value = node["additionalProperties"]
            if not isinstance(value, bool):
                check(value, f"{where}.additionalProperties")
                if "properties" in node:
                    fail(where, "declared properties together with an additionalProperties schema are not supported")
        if "items" in node:
            check(node["items"], f"{where}.items")
        for keyword in ("minLength", "maxLength", "minItems", "maxItems"):
            if keyword in node and (isinstance(node[keyword], bool) or not isinstance(node[keyword], int) or node[keyword] < 0):
                fail(where, f"{keyword} must be a non-negative integer")
        for low, high in (("minLength", "maxLength"), ("minItems", "maxItems"), ("minimum", "maximum")):
            if low in node and high in node and node[low] > node[high]:
                fail(where, f"{low} is greater than {high}")
        for keyword in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
            if keyword in node and (isinstance(node[keyword], bool) or not isinstance(node[keyword], (int, float))):
                fail(where, f"{keyword} must be a number")
        if "pattern" in node:
            try:
                re.compile(node["pattern"])
            except re.error as error:
                fail(where, f"pattern does not compile: {error}")
        if "format" in node and node["format"] != "date-time":
            fail(where, f"format {node['format']!r} is not supported (only date-time)")
        if "uniqueItems" in node and not isinstance(node["uniqueItems"], bool):
            fail(where, "uniqueItems must be a boolean")
        if "x-sequence-index" in node and not isinstance(node["x-sequence-index"], str):
            fail(where, "x-sequence-index must be a field name")
        if "x-equal-fields" in node:
            entries = node["x-equal-fields"]
            if not isinstance(entries, list):
                fail(where, "x-equal-fields must be an array")
            else:
                for entry in entries:
                    if not isinstance(entry, dict) or set(entry) != {"id", "a", "b", "description"}:
                        fail(where, "x-equal-fields entries need exactly id, a, b, description")
        for keyword in ("anyOf", "oneOf", "allOf"):
            if keyword in node:
                values = node[keyword]
                if not isinstance(values, list) or not values:
                    fail(where, f"{keyword} must be a non-empty array")
                else:
                    for index, sub in enumerate(values):
                        check(sub, f"{where}.{keyword}[{index}]")
        for keyword in ("not", "if", "then", "else"):
            if keyword in node:
                check(node[keyword], f"{where}.{keyword}")
        if ("then" in node or "else" in node) and "if" not in node:
            fail(where, "then / else without if")
        if "if" in node and "then" not in node and "else" not in node:
            fail(where, "if without then / else")

    check(document, "$")
    # $defs entries are schemas in their own right
    for def_name, definition in (document.get("$defs") or {}).items():
        check(definition, f"$.$defs.{def_name}")
    return problems


def shared_definition_problems(schemas: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """Same-named ``$defs`` must carry the same constraints in every file."""

    problems: list[str] = []
    seen: dict[str, tuple[str, dict[str, Any]]] = {}
    for name, document in schemas:
        for def_name, definition in (document.get("$defs") or {}).items():
            constraints = {key: value for key, value in definition.items() if key not in ("title", "description")}
            if def_name in seen and seen[def_name][1] != constraints:
                problems.append(f"$defs.{def_name} differs between {seen[def_name][0]} and {name}")
            else:
                seen.setdefault(def_name, (name, constraints))
    return problems


# ---------------------------------------------------------------------------
# Python source emission
# ---------------------------------------------------------------------------


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else [value]


def _pascal(name: str) -> str:
    return "".join(part[:1].upper() + part[1:] for part in name.split("_") if part)


def _singular(name: str) -> str:
    if len(name) > 4 and name.endswith("s") and not name.endswith(("ss", "us", "is")):
        return name[:-1]
    return name


def _quote(text: str) -> str:
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _top_level_terms(expr: str) -> tuple[list[str], str] | None:
    """Split a boolean expression at its top-level ``and`` / ``or``; None when there is none."""

    depth = 0
    quote: str | None = None
    escaped = False
    terms: list[str] = []
    operator = ""
    start = 0
    index = 0
    while index < len(expr):
        char = expr[index]
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif depth == 0 and expr.startswith(" and ", index):
            if operator == "or":
                return None  # mixed top-level operators: precedence must not be re-arranged
            terms.append(expr[start:index])
            operator = "and"
            start = index + 5
            index = start
            continue
        elif depth == 0 and expr.startswith(" or ", index):
            if operator == "and":
                return None
            terms.append(expr[start:index])
            operator = "or"
            start = index + 4
            index = start
            continue
        index += 1
    if not terms:
        return None
    terms.append(expr[start:])
    return terms, operator


def _wraps_whole(expr: str) -> bool:
    """True when the first ``(`` of ``expr`` is closed only by the last character."""

    depth = 0
    quote: str | None = None
    escaped = False
    for index, char in enumerate(expr):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0 and index != len(expr) - 1:
                return False
    return depth == 0


def _first_bracket_group(expr: str) -> tuple[str, str, str] | None:
    """Split ``expr`` at its first bracket group: ``head`` (ends with the opener), body, ``tail``."""

    depth = 0
    quote: str | None = None
    escaped = False
    opened = -1
    for index, char in enumerate(expr):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char in "([{":
            if depth == 0 and opened == -1:
                opened = index
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0 and opened != -1:
                return expr[: opened + 1], expr[opened + 1 : index], expr[index:]
    return None


def _text_chunks(text: str, width: int = 96) -> list[str]:
    """Split a message at word boundaries into chunks of at most ``width`` characters."""

    chunks: list[str] = []
    current = ""
    for word in text.split(" "):
        candidate = word if not current else current + " " + word
        if current and len(candidate) > width:
            chunks.append(current)
            current = word
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def _raise(message: str, indent: str) -> list[str]:
    """``raise ValueError("...")`` with a long message written as adjacent string literals."""

    line = f"{indent}raise ValueError({_quote(message)})"
    if len(line) <= 118:
        return [line]
    chunks = _text_chunks(message)
    # adjacent string literals are concatenated WITHOUT a separator: every chunk but the last keeps its trailing space
    literals = [indent + "    " + _quote(chunk + (" " if index < len(chunks) - 1 else "")) for index, chunk in enumerate(chunks)]
    return [f"{indent}raise ValueError(", *literals, f"{indent})"]


def _wrap(expr: str, indent: str, width: int = 118) -> list[str]:
    """Wrap a long boolean expression over several lines (valid inside parentheses)."""

    expr = expr.strip()
    if len(indent) + len(expr) <= width:
        return [indent + expr]
    split = _top_level_terms(expr)
    if split is None and expr.startswith("(") and expr.endswith(")") and _wraps_whole(expr):
        split = _top_level_terms(expr[1:-1])  # peel one pair of parentheses that wraps the whole expression
    if split is None:
        # An atom (a call, a generator expression, a literal) is never broken up: a ``for``
        # clause must stay bound to its own expression.  It stays on one line.
        return [indent + expr]
    terms, operator = split
    lines: list[str] = []
    for position, term in enumerate(terms):
        term = term.strip()
        lead = indent if position == 0 else indent + operator + " "
        if len(lead) + len(term) <= width:
            lines.append(lead + term)
            continue
        lines.append(lead + "(")
        lines.extend(_wrap(term, indent + "    ", width))
        lines.append(indent + ")")
    return lines


def _statement(keyword: str, expr: str, indent: str) -> list[str]:
    """``if (expr):`` / ``if not (expr):`` with the expression wrapped when it is long."""

    lines = _wrap(expr, indent + "    ")
    if len(lines) == 1:
        return [f"{indent}{keyword} ({lines[0].strip()}):"]
    return [f"{indent}{keyword} (", *lines, f"{indent}):"]


def _summary(text: str, limit: int = 180) -> str:
    """First sentence of a description, cut at ``limit``; the full text stays in the schema."""

    text = " ".join(str(text).split())
    match = re.match(r"^(.+?[.!?])(\s|$)", text)
    if match and len(match.group(1)) <= limit:
        return match.group(1).replace('"""', "'''")
    cut = text[:limit].rstrip() + ("..." if len(text) > limit else "")
    return cut.replace('"""', "'''")


def _constraints(definition: dict[str, Any]) -> dict[str, Any]:
    """A definition without its annotation keywords (two files may describe the same type differently)."""

    return {key: value for key, value in definition.items() if key not in ("title", "description")}


_NON_STRUCTURAL = ("title", "description", "$comment", "default", "examples", "deprecated",
                   "$schema", "$id", "$defs", "x-schema-id", "x-draft", "x-extra-fields")


def _signature(node: Any) -> Any:
    """A schema reduced to its structural content, so two files can share one generated model."""

    if isinstance(node, dict):
        return {key: _signature(value) for key, value in sorted(node.items()) if key not in _NON_STRUCTURAL}
    if isinstance(node, list):
        return [_signature(item) for item in node]
    return node


_TYPE_CHECKS = {
    "null": "_rt.eq({e}, None)",
    "object": "_rt.is_obj({e})",
    "array": "_rt.is_array({e})",
    "string": "_rt.is_str({e})",
    "boolean": "_rt.is_bool({e})",
    "integer": "_rt.is_int({e})",
    "number": "_rt.is_num({e})",
}

#: Attribute names a Pydantic model owns; a JSON property with one of these names cannot be mapped.
_PYDANTIC_RESERVED = frozenset(
    {
        "model_config", "model_fields", "model_computed_fields", "model_extra", "model_fields_set",
        "model_construct", "model_copy", "model_dump", "model_dump_json", "model_json_schema",
        "model_parametrized_name", "model_post_init", "model_rebuild", "model_validate",
        "model_validate_json", "model_validate_strings",
    }
)


class Model:
    """One generated Pydantic model: an object schema with declared properties."""

    def __init__(self, name: str, schema: dict[str, Any], schema_id: str) -> None:
        self.name = name
        self.schema = schema
        self.schema_id = schema_id
        self.lines: list[str] = []
        self.rule_lines: list[str] = []
        self.schema_ids: list[str] = [schema_id]


class Generator:
    def __init__(
        self,
        schemas: list[tuple[str, dict[str, Any]]],
        crosswalk: dict[str, Any],
        *,
        field_descriptions: bool = False,
    ) -> None:
        self.schemas = schemas
        self.crosswalk = crosswalk
        # Field descriptions live in the schemas; the committed module carries types,
        # constraints and rules only (--field-descriptions adds them for local reading).
        self.field_descriptions = field_descriptions
        self.definitions: dict[str, tuple[dict[str, Any], str]] = {}
        self.models_by_schema: dict[int, Model] = {}
        self.inline_names: dict[str, str] = {}
        self.aliases: dict[str, str] = {}
        self.alias_order: list[str] = []
        self.current_schema_id = ""

    # -- registration -------------------------------------------------------

    def register(self) -> None:
        for _name, document in self.schemas:
            schema_id = str(document["x-schema-id"])
            for def_name, definition in (document.get("$defs") or {}).items():
                known = self.definitions.get(def_name)
                if known is not None and _constraints(known[0]) != _constraints(definition):
                    raise UnsupportedSchema(f"$defs.{def_name} differs between schemas")
                self.definitions.setdefault(def_name, (definition, schema_id))
        for _name, document in self.schemas:
            self.current_schema_id = str(document["x-schema-id"])
            self._claim_name(str(document["title"]))
            self._model_for(document, str(document["title"]), self.current_schema_id)
        for def_name, (definition, schema_id) in self.definitions.items():
            self.current_schema_id = schema_id
            if "properties" in definition:
                self._claim_name(def_name)
                self._model_for(definition, def_name, schema_id)
            else:
                self._alias_for(definition, def_name)

    def _claim_name(self, name: str) -> None:
        if not IDENTIFIER.match(name):
            raise UnsupportedSchema(f"{name!r} is not a usable model name")
        if name in self.aliases:
            raise UnsupportedSchema(f"{name!r} is used both as a model name and as an enum definition")

    def _model_for(self, schema: dict[str, Any], name: str, schema_id: str) -> Model:
        existing = self.models_by_schema.get(id(schema))
        if existing is not None:
            return existing
        self._claim_name(name)
        signature = _signature(schema)
        for existing in self.models_by_schema.values():
            if existing.name == name:
                if _signature(existing.schema) == signature:
                    if schema_id not in existing.schema_ids:
                        existing.schema_ids.append(schema_id)
                    return existing  # the same object schema in two files: one generated model
                raise UnsupportedSchema(f"two different object schemas would both be named {name!r}")
        model = Model(name, schema, schema_id)
        self.models_by_schema[id(schema)] = model
        self._build(model)
        return model

    def _alias_for(self, schema: dict[str, Any], name: str) -> str:
        if name not in self.aliases:
            if "enum" not in schema and "const" not in schema:
                self.aliases[name] = self.annotated(schema, name)
            else:
                extra = sorted(set(schema) - {"const", "enum", "type", *ANNOTATIONS})
                if extra:
                    raise UnsupportedSchema(f"$defs.{name}: enum / const with constraints {extra}")
                values = [schema["const"]] if "const" in schema else list(schema["enum"])
                expression = "_t.Literal[" + ", ".join("None" if value is None else repr(value) for value in values) + "]"
                if any(isinstance(value, int) and not isinstance(value, bool) for value in values):
                    expression = f"_t.Annotated[{expression}, _rt.NOT_BOOL]"
                self.aliases[name] = expression
            self.alias_order.append(name)
        return self.aliases[name]

    def _inline_model(self, schema: dict[str, Any], where: str) -> Model:
        """Register (once) the model of an inline object schema located at ``where``."""

        if where in self.inline_names:
            return self.model_by_name(self.inline_names[where])
        title = schema.get("title")
        if isinstance(title, str) and IDENTIFIER.match(title):
            name = title
        else:
            item = where.endswith("[]")
            base = where[: -len("[]")] if item else where
            owner, _, field = base.rpartition(".")
            name = f"{owner}{_pascal(_singular(field) if item else field)}"
        self.inline_names[where] = name
        return self._model_for(schema, name, self.current_schema_id)

    def model_by_name(self, name: str) -> Model:
        for model in self.models_by_schema.values():
            if model.name == name:
                return model
        raise KeyError(name)

    # -- type expressions ---------------------------------------------------

    def annotated(self, schema: dict[str, Any], where: str) -> str:
        """Return a self-contained Python type expression for ``schema``."""

        if "$ref" in schema:
            match = LOCAL_REF.match(str(schema["$ref"]))
            if match is None:
                raise UnsupportedSchema(f"{where}: only a local $ref is supported")
            target = match.group(1)
            if target in self.aliases:
                return self.aliases[target]
            definition, schema_id = self.definitions[target]
            if "properties" in definition:
                return self._model_for(definition, target, schema_id).name
            return self._alias_for(definition, target)
        if "const" in schema or "enum" in schema:
            extra = sorted(set(schema) - {"const", "enum", "type", *ANNOTATIONS})
            if extra:
                raise UnsupportedSchema(f"{where}: enum / const with constraints {extra}")
            values = [schema["const"]] if "const" in schema else list(schema["enum"])
            expression = "_t.Literal[" + ", ".join("None" if value is None else repr(value) for value in values) + "]"
            if any(isinstance(value, int) and not isinstance(value, bool) for value in values):
                expression = f"_t.Annotated[{expression}, _rt.NOT_BOOL]"
            return expression
        if "anyOf" in schema or "oneOf" in schema:
            branches: list[str] = []
            for branch in schema.get("anyOf") or schema.get("oneOf"):
                expression = self.annotated(branch, where)
                if expression not in branches:
                    branches.append(expression)
            return branches[0] if len(branches) == 1 else "_t.Union[" + ", ".join(branches) + "]"
        if "properties" in schema:
            name = self._inline_model(schema, where).name
            return f"_t.Optional[{name}]" if "null" in _as_list(schema.get("type") or []) else name

        forbidden: list[str] = []
        for item in schema.get("allOf") or []:
            if "not" in item and set(item["not"]) == {"pattern"}:
                forbidden.append(str(item["not"]["pattern"]))
            else:
                raise UnsupportedSchema(f"{where}: allOf member {sorted(item)} is not supported")
        if "not" in schema:
            if set(schema["not"]) == {"pattern"}:
                forbidden.append(str(schema["not"]["pattern"]))
            else:
                raise UnsupportedSchema(f"{where}: not {sorted(schema['not'])} is not supported")

        meta: list[str] = []
        kwargs: dict[str, Any] = {}
        declared = _as_list(schema["type"]) if "type" in schema else []
        nullable = "null" in declared
        primary = [item for item in declared if item != "null"]
        if not primary:
            # `{"type": "null"}` is the JSON null, never "anything or null".
            return "None" if nullable else "_t.Any"
        if len(primary) > 1:
            expression = "_t.Union[" + ", ".join(self._single(schema, item, where) for item in primary) + "]"
        elif primary:
            expression, meta, kwargs = self._single_with_constraints(schema, primary[0], where)
        elif "additionalProperties" in schema:
            expression, meta, kwargs = self._single_with_constraints(schema, "object", where)
        else:
            unknown = sorted(set(schema) - {*ANNOTATIONS, "type"})
            if unknown:
                raise UnsupportedSchema(f"{where}: keywords {unknown} without a type")
            expression = "_t.Any"
        if forbidden:
            meta.append("_rt.reject_patterns(" + ", ".join(repr(item) for item in forbidden) + ")")
        if kwargs:
            meta.append("_Field(" + ", ".join(f"{key}={value!r}" for key, value in kwargs.items()) + ")")
        if meta:
            expression = "_t.Annotated[" + expression + ", " + ", ".join(meta) + "]"
        return f"_t.Optional[{expression}]" if nullable else expression

    def _single(self, schema: dict[str, Any], kind: str, where: str) -> str:
        expression, meta, kwargs = self._single_with_constraints(schema, kind, where)
        meta = list(meta)
        if kwargs:
            meta.append("_Field(" + ", ".join(f"{key}={value!r}" for key, value in kwargs.items()) + ")")
        return f"_t.Annotated[{expression}, {', '.join(meta)}]" if meta else expression

    def _single_with_constraints(self, schema: dict[str, Any], kind: str, where: str) -> tuple[str, list[str], dict[str, Any]]:
        meta: list[str] = []
        kwargs: dict[str, Any] = {}
        for keyword, argument in (("minimum", "ge"), ("maximum", "le"), ("exclusiveMinimum", "gt"), ("exclusiveMaximum", "lt")):
            if keyword in schema:
                kwargs[argument] = schema[keyword]
        for keyword, argument in (("minLength", "min_length"), ("maxLength", "max_length")):
            if keyword in schema:
                kwargs[argument] = int(schema[keyword])
        if kind == "string":
            expression = "_rt.JsonString"
            if "pattern" in schema:
                kwargs["pattern"] = str(schema["pattern"])
            if "format" in schema:
                if schema["format"] != "date-time":  # the only format whose assertion is implemented
                    raise UnsupportedSchema(f"{where}: format {schema['format']!r} cannot be asserted")
                meta.append("_rt.iso8601")
        elif kind == "boolean":
            expression = "_rt.JsonBoolean"
        elif kind == "integer":
            expression = "_rt.JsonInteger"
        elif kind == "number":
            expression = "_rt.JsonNumber"
        elif kind == "array":
            meta.append("_rt.STRICT_LIST")
            expression = f"list[{self.annotated(schema['items'], where + '[]')}]" if "items" in schema else "list[_t.Any]"
            if schema.get("uniqueItems"):
                meta.append("_rt.unique_items")
            if "minItems" in schema:
                kwargs["min_length"] = int(schema["minItems"])
            if "maxItems" in schema:
                kwargs["max_length"] = int(schema["maxItems"])
        elif kind == "object":
            value = schema.get("additionalProperties", True)
            if isinstance(value, dict):
                expression = f"dict[_rt.JsonString, {self.annotated(value, where + '{}')}]"
            else:
                expression = "dict[_rt.JsonString, _t.Any]"
        else:
            raise UnsupportedSchema(f"{where}: type {kind!r}")
        return expression, meta, kwargs

    # -- model construction -------------------------------------------------

    def _build(self, model: Model) -> None:
        schema = model.schema
        if "object" not in _as_list(schema.get("type") or ["object"]):
            raise UnsupportedSchema(f"{model.name}: a model must be an object schema")
        properties: dict[str, Any] = schema.get("properties") or {}
        if not properties:
            raise UnsupportedSchema(f"{model.name}: a model needs declared properties")
        if isinstance(schema.get("additionalProperties"), dict):
            raise UnsupportedSchema(f"{model.name}: additionalProperties schema together with declared properties")
        required = list(schema.get("required") or [])
        if [key for key in required if key not in properties]:
            raise UnsupportedSchema(f"{model.name}: required fields not declared")
        extra = "allow" if schema.get("additionalProperties", True) else "forbid"
        # JSON field names such as `model_profile_ref` are legal; Pydantic only protects
        # the `model_` prefix by a warning, which is switched off for such models.
        config = f'_ConfigDict(extra="{extra}"' + (", protected_namespaces=()" if any(key.startswith("model_") for key in properties) else "") + ")"
        body = [f"class {model.name}(_BaseModel):", f'    """{_summary(schema.get("description") or schema.get("title") or model.name)}"""', f"    model_config = {config}"]
        for field, subschema in properties.items():
            if field.startswith("_") or field in _PYDANTIC_RESERVED:
                raise UnsupportedSchema(f"{model.name}.{field}: field name conflicts with the Pydantic namespace")
            expression = self.annotated(subschema, f"{model.name}.{field}")
            description = (subschema.get("description") or subschema.get("title")) if self.field_descriptions else None
            if field in required:
                default = f" = _Field(description={_quote(description)})" if description else ""
            else:
                default = f" = _Field(default=None, description={_quote(description)})" if description else " = None"
            body.append(f"    {field}: {expression}{default}")
        model.lines = body

    def _rules(self, model: Model, body: list[str]) -> None:
        schema = model.schema
        prefix = ", ".join(model.schema_ids)
        calls: list[str] = []
        for index, item in enumerate(schema.get("allOf") or [], start=1):
            rule_id = str(item.get("x-rule-id") or f"rule_{index}")
            detail = str(item.get("description") or "the then-branch of the schema rule does not hold")
            message = f"{prefix}: rule '{rule_id}' violated: {detail}"
            if "if" in item:
                lines = _statement("if", self._compile(item["if"], "d"), "")
                lines += _statement("if not", self._compile(item.get("then") or {}, "d"), "    ")
                lines += _raise(message, "        ")
                if "else" in item:
                    lines.append("    else:")
                    lines += _statement("if not", self._compile(item["else"], "d"), "        ")
                    lines += _raise(message, "            ")
                calls.append("\n".join(lines))
            else:
                lines = _statement("if not", self._compile(item, "d"), "")
                lines += _raise(message, "    ")
                calls.append("\n".join(lines))
        for equal in schema.get("x-equal-fields") or []:
            calls.append(
                f"_rt.equal_fields(d, {_quote(equal['a'])}, {_quote(equal['b'])}, {_quote(equal['id'])}, {_quote(prefix)})"
            )
        for field, subschema in (schema.get("properties") or {}).items():
            if subschema.get("type") != "array":
                continue
            unique = subschema.get("x-unique-by") or []
            if unique:
                keys = ", ".join(repr(key) for key in unique) + ("," if len(unique) == 1 else "")
                rule_id = f"{field}_unique_by_{'_'.join(unique)}"
                calls.append(
                    f'if "{field}" in d:\n    _rt.unique_by(d["{field}"], ({keys}), "{rule_id}", {_quote(prefix)})'
                )
            if subschema.get("x-sequence-index"):
                rule_id = f"{field}_sequence_index"
                calls.append(
                    f'if "{field}" in d:\n    _rt.sequence_index(d["{field}"], "{subschema["x-sequence-index"]}", "{rule_id}", {_quote(prefix)})'
                )
        if not calls or model.rule_lines:
            return
        function = f"_rules_{model.name}"
        model.rule_lines = [f"def {function}(d: dict) -> None:"]
        for call in calls:
            model.rule_lines.extend("    " + line for line in call.split("\n"))
        model.rule_lines.append("")
        body.append('    @_model_validator(mode="after")')
        body.append(f'    def _contract_rules(self) -> "{model.name}":')
        body.append(f"        {function}(self.model_dump(exclude_unset=True))")
        body.append("        return self")

    def _compile(self, schema: dict[str, Any], expr: str) -> str:
        """Compile a JSON Schema condition into a Python boolean expression over ``expr``."""

        terms: list[str] = []
        if "$ref" in schema:
            match = LOCAL_REF.match(str(schema["$ref"]))
            if match is None:
                raise UnsupportedSchema(f"only a local $ref is supported: {schema['$ref']}")
            terms.append(self._compile(self.definitions[match.group(1)][0], expr))
        if "const" in schema:
            terms.append(f"_rt.eq({expr}, {schema['const']!r})")
        if "enum" in schema:
            terms.append(f"_rt.one_of({expr}, {tuple(schema['enum'])!r},)")
        for kind in _as_list(schema["type"]) if "type" in schema else []:
            terms.append(_TYPE_CHECKS[kind].format(e=expr))
        for key in schema.get("required") or []:
            terms.append(f"{expr}.get({key!r}, _M) is not _M")
        for key, sub in (schema.get("properties") or {}).items():
            child = f"{expr}[{key!r}]"
            terms.append(f"(not _rt.is_obj({expr}) or {expr}.get({key!r}, _M) is _M or ({self._compile(sub, child)}))")
        if "items" in schema:
            terms.append(f"(not _rt.is_array({expr}) or all({self._compile(schema['items'], '_it')} for _it in {expr}))")
        if "minLength" in schema:
            terms.append(f"(not _rt.is_str({expr}) or len({expr}) >= {int(schema['minLength'])})")
        if "maxLength" in schema:
            terms.append(f"(not _rt.is_str({expr}) or len({expr}) <= {int(schema['maxLength'])})")
        if "pattern" in schema:
            terms.append(f"(not _rt.is_str({expr}) or _rt.matches({expr}, {schema['pattern']!r}))")
        if "minItems" in schema:
            terms.append(f"(not _rt.is_array({expr}) or len({expr}) >= {int(schema['minItems'])})")
        if "maxItems" in schema:
            terms.append(f"(not _rt.is_array({expr}) or len({expr}) <= {int(schema['maxItems'])})")
        if "anyOf" in schema:
            terms.append("(" + " or ".join(f"({self._compile(sub, expr)})" for sub in schema["anyOf"]) + ")")
        if "oneOf" in schema:
            terms.append("_rt.exactly_one((" + ", ".join(f"({self._compile(sub, expr)})" for sub in schema["oneOf"]) + ",))")
        if "allOf" in schema:
            terms.append("(" + " and ".join(f"({self._compile(sub, expr)})" for sub in schema["allOf"]) + ")")
        if "not" in schema:
            terms.append(f"(not ({self._compile(schema['not'], expr)}))")
        return " and ".join(terms) if terms else "True"

    # -- ordering and rendering --------------------------------------------

    def _dependencies(self, model: Model) -> list[Model]:
        names: list[str] = []

        def visit(node: Any) -> None:
            if isinstance(node, dict):
                match = LOCAL_REF.match(str(node.get("$ref", "")))
                if match and match.group(1) in self.definitions:
                    dependency = self.models_by_schema.get(id(self.definitions[match.group(1)][0]))
                    if dependency is not None and dependency is not model and dependency.name not in names:
                        names.append(dependency.name)
                for key, value in node.items():
                    if key != "$defs":
                        visit(value)
            elif isinstance(node, list):
                for item in node:
                    visit(item)

        visit(model.schema)
        return [self.model_by_name(name) for name in names]

    def ordered_models(self) -> list[Model]:
        order: list[Model] = []
        placed: set[str] = set()
        visiting: set[str] = set()

        def visit(model: Model) -> None:
            if model.name in placed:
                return
            if model.name in visiting:
                raise UnsupportedSchema(f"circular model reference through {model.name}")
            visiting.add(model.name)
            for dependency in sorted(self._dependencies(model), key=lambda item: item.name):
                visit(dependency)
            visiting.discard(model.name)
            placed.add(model.name)
            order.append(model)

        for model in sorted(self.models_by_schema.values(), key=lambda item: item.name):
            visit(model)
        return order

    def render(self) -> str:
        self.register()
        out: list[str] = []
        out.append('"""GENERATED - do not edit.')
        out.append("")
        out.append("Pydantic v2 models of the contracts source (RPH/contracts/schemas/*.schema.json)")
        out.append("plus the embedded ID/status crosswalk")
        out.append("(RPH/contracts/crosswalk/legacy-status-crosswalk.v1.json).")
        out.append("Generator: packages/acp-contracts/tools/generate.py (acp-contracts 0.1.0, deterministic).")
        out.append("Regenerate: python packages/acp-contracts/tools/generate.py")
        out.append("Zero-diff gate: packages/acp-contracts/tests/test_acp_contracts_generated.py regenerates")
        out.append("this module and compares bytes.  Never edit it by hand; edit the schemas.")
        out.append("")
        out.append("Source SHA-256 at generation time (LF-normalised text of each source file):")
        for path in schema_files():
            out.append(f"    {path.name:<46} {sha256_file(path)}")
        out.append(f'    {"crosswalk/legacy-status-crosswalk.v1.json":<46} {sha256_file(CROSSWALK_PATH)}')
        out.append("")
        out.append("JSON Schema -> Pydantic v2 (strict JSON typing, see acp_contracts/_schema_runtime.py):")
        out.append('additionalProperties false -> extra="forbid", otherwise extra="allow"; cross-field rules')
        out.append("(allOf / if / then / x-* extensions) are model_validator rules that see the model as plain")
        out.append("data.  Constructs outside the supported subset make the generator raise; nothing is")
        out.append("approximated.")
        out.append('"""')
        out.append("")
        out.append("from __future__ import annotations")
        out.append("")
        out.append("import json as _json")
        out.append("import typing as _t")
        out.append("")
        out.append("from pydantic import BaseModel as _BaseModel, ConfigDict as _ConfigDict, Field as _Field")
        out.append("from pydantic import model_validator as _model_validator")
        out.append("")
        out.append("from acp_contracts import _schema_runtime as _rt")
        out.append("")
        out.append("_M = _rt.MISSING")
        out.append("")
        models = self.ordered_models()
        public = [model.name for model in models] + list(self.alias_order) + ["CROSSWALK", "CROSSWALK_JSON", "SCHEMA_SHA256"]
        out.append("__all__ = [")
        for name in public:
            out.append(f"    {_quote(name)},")
        out.append("]")
        out.append("")
        out.append("# -- enum and scalar definitions (shared verbatim between schemas) ------------------")
        out.append("")
        for name in self.alias_order:
            out.append(f"{name} = {self.aliases[name]}")
        out.append("")
        out.append("# -- schema digests (sha256 of each source file at generation time) ------------------")
        out.append("SCHEMA_SHA256: _t.Final[dict[str, str]] = {")
        for path in schema_files():
            out.append(f"    {_quote(schema_id_of(path.name))}: {_quote(sha256_file(path))},")
        out.append("}")
        out.append("")
        for model in models:
            self._rules(model, model.lines)  # after registration: a model shared by two schemas names both
        out.append("# -- cross-field rules (JSON Schema allOf / if / then / x-* extensions) ---------------")
        out.append("")
        for model in models:
            out.extend(model.rule_lines)
        out.append("# -- generated models ---------------------------------------------------------------")
        out.append("")
        for model in models:
            out.extend(model.lines)
            out.append("")
        out.append("# -- embedded ID/status crosswalk --------------------------------------------------")
        out.append("# CROSSWALK_JSON is the canonical JSON text (acp.canonical-json.v1) of the crosswalk")
        out.append("# document, embedded as an ASCII string literal so the package needs no data files.")
        text = json.dumps(self.crosswalk, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        literal = json.dumps(text)  # an ASCII Python string literal (JSON and Python escapes agree)
        out.append("CROSSWALK_JSON: _t.Final[str] = (")
        for chunk in _literal_chunks(literal[1:-1], 150):
            out.append(f"    {_quote_literal(chunk)}")
        out.append(")")
        out.append("CROSSWALK: _t.Final[dict[str, _t.Any]] = _json.loads(CROSSWALK_JSON)")
        out.append("")
        return "\n".join(out)


def _literal_chunks(body: str, width: int) -> list[str]:
    """Split a string-literal body into adjacent-literal chunks, never inside an escape sequence."""

    chunks: list[str] = []
    start = 0
    while start < len(body):
        end = min(start + width, len(body))
        # A chunk must not end between a backslash and the character it escapes.
        while end < len(body) and (end - start - _trailing_backslashes(body, start, end)) % 2 == 1 and body[end - 1] == "\\":
            end -= 1
        if end <= start:
            end = start + 2
        chunks.append(body[start:end])
        start = end
    return chunks


def _trailing_backslashes(text: str, start: int, end: int) -> int:
    count = 0
    index = end - 1
    while index >= start and text[index] == "\\":
        count += 1
        index -= 1
    return count


def _quote_literal(chunk: str) -> str:
    return '"' + chunk + '"'


def generate(*, field_descriptions: bool = False) -> str:
    schemas = load_schemas()
    problems = shared_definition_problems(schemas)
    for name, document in schemas:
        problems.extend(check_schema_structure(document, name))
    if problems:
        raise UnsupportedSchema("; ".join(problems))
    crosswalk = json.loads(CROSSWALK_PATH.read_text(encoding="utf-8"))
    return Generator(schemas, crosswalk, field_descriptions=field_descriptions).render()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate acp_contracts/models.py from the contracts schemas.")
    parser.add_argument("--check", action="store_true", help="exit 1 when the committed models.py differs")
    parser.add_argument("--out", type=Path, default=None, help="write models.py into this directory instead")
    parser.add_argument(
        "--field-descriptions",
        action="store_true",
        help="also copy every field description from the schemas (not the committed form)",
    )
    args = parser.parse_args(argv)
    text = generate(field_descriptions=args.field_descriptions)
    target = OUTPUT if args.out is None else args.out / "models.py"
    if args.check:
        current = target.read_text(encoding="utf-8") if target.is_file() else None
        if current == text:
            return 0
        sys.stderr.write(f"stale: {target} differs from the schemas; regenerate it\n")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
