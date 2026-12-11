#!/usr/bin/env node
// Deterministic generator: JSON Schema (subset) -> contracts/generated/typescript/acp_contracts.d.ts
//
// Dev-time tool, dependency-free (Node >= 20, core modules only).  Run it from anywhere:
//
//     node packages/acp-contracts/tools/generate_ts.mjs            // rewrite the committed .d.ts
//     node packages/acp-contracts/tools/generate_ts.mjs --check    // exit 1 when the committed file differs
//     node packages/acp-contracts/tools/generate_ts.mjs --out DIR  // write DIR/acp_contracts.d.ts instead
//
// The output is a pure function of the schema files in RPH/contracts/schemas: no time stamps,
// no absolute paths, LF newlines.  The zero-diff test regenerates it and compares bytes.
//
// TypeScript types are STRUCTURAL: they describe the shape (names, required / optional,
// nullable, literal unions) and carry every constraint and cross-field rule as JSDoc, because
// the type system cannot express `additionalProperties: false`, `pattern` or `if / then`.
// TypeScript never validates and never normalises science (T00 capability map, Tier 0 blocker);
// validation is the job of acp_contracts.models (Python) or of a JSON Schema validator.
//
// Supported subset: identical to tools/generate.py.  A construct outside it throws.

import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PACKAGE_DIR = path.resolve(HERE, ".."); // packages/acp-contracts: the distribution project
const RPH_ROOT = path.resolve(PACKAGE_DIR, "..", ".."); // the repository root (checkout layout)
const SCHEMA_DIR = path.join(RPH_ROOT, "contracts", "schemas");
const OUTPUT = path.join(RPH_ROOT, "contracts", "generated", "typescript", "acp_contracts.d.ts");

const IDENTIFIER = /^[A-Z][A-Za-z0-9]*$/;
const LOCAL_REF = /^#\/\$defs\/([A-Z][A-Za-z0-9]*)$/;
const TYPES = ["object", "array", "string", "integer", "number", "boolean", "null"];
const ANNOTATIONS = new Set(["title", "description", "$comment", "default", "examples", "deprecated"]);
const NON_STRUCTURAL = new Set([...ANNOTATIONS, "$schema", "$id", "$defs", "x-schema-id", "x-draft", "x-extra-fields"]);

class UnsupportedSchema extends Error {}

function fail(message) {
  throw new UnsupportedSchema(message);
}

function sha256File(file) {
  // LF-normalised: stable when git re-checks the schemas with CRLF.
  return crypto.createHash("sha256").update(fs.readFileSync(file).toString("latin1").replace(/\r\n/g, "\n"), "latin1").digest("hex");
}

function schemaFiles() {
  return fs.readdirSync(SCHEMA_DIR).filter((name) => name.endsWith(".schema.json")).sort().map((name) => path.join(SCHEMA_DIR, name));
}

function asList(value) {
  return Array.isArray(value) ? value : [value];
}

function pascal(name) {
  return name.split("_").filter(Boolean).map((part) => part[0].toUpperCase() + part.slice(1)).join("");
}

function singular(name) {
  return name.length > 4 && name.endsWith("s") && !/(ss|us|is)$/.test(name) ? name.slice(0, -1) : name;
}

function schemaIdOf(file) {
  return path.basename(file).slice(0, -".schema.json".length);
}

function quote(value) {
  return JSON.stringify(String(value));
}

/** JSON Schema constraint keywords -> JSDoc tags (TypeScript cannot express them). */
function constraintTags(schema) {
  const tags = [];
  if (schema.pattern !== undefined) tags.push(`@pattern ${schema.pattern}`);
  if (schema.minLength !== undefined) tags.push(`@minLength ${schema.minLength}`);
  if (schema.maxLength !== undefined) tags.push(`@maxLength ${schema.maxLength}`);
  if (schema.minimum !== undefined) tags.push(`@minimum ${schema.minimum}`);
  if (schema.maximum !== undefined) tags.push(`@maximum ${schema.maximum}`);
  if (schema.exclusiveMinimum !== undefined) tags.push(`@exclusiveMinimum ${schema.exclusiveMinimum}`);
  if (schema.exclusiveMaximum !== undefined) tags.push(`@exclusiveMaximum ${schema.exclusiveMaximum}`);
  if (schema.minItems !== undefined) tags.push(`@minItems ${schema.minItems}`);
  if (schema.maxItems !== undefined) tags.push(`@maxItems ${schema.maxItems}`);
  if (schema.uniqueItems) tags.push("@uniqueItems true");
  if (schema.format !== undefined) tags.push(`@format ${schema.format}`);
  for (const item of asList(schema.allOf || [])) {
    if (item.not && item.not.pattern) tags.push(`@notPattern ${item.not.pattern}`);
  }
  if (schema.not && schema.not.pattern) tags.push(`@notPattern ${schema.not.pattern}`);
  return tags;
}

function ruleTags(schema) {
  const tags = [];
  for (const item of asList(schema.allOf || [])) {
    if (item.if) {
      tags.push(`@rule ${item["x-rule-id"] || "rule"}: ${item.description || "if-condition must hold"}`);
    } else {
      tags.push(`@rule ${item["x-rule-id"] || "rule"}: unconditional assertion`);
    }
  }
  for (const equal of schema["x-equal-fields"] || []) {
    tags.push(`@rule ${equal.id}: ${equal.a} === ${equal.b}`);
  }
  for (const [field, sub] of Object.entries(schema.properties || {})) {
    if (sub["x-unique-by"]) tags.push(`@rule ${field} entries unique by ${sub["x-unique-by"].join(", ")}`);
    if (sub["x-sequence-index"]) tags.push(`@rule ${field}[i].${sub["x-sequence-index"]} === i`);
  }
  return tags;
}

/** Render a JSDoc block; a null entry makes one blank line (description / tag separator). */
function docBlock(lines, indent) {
  const body = [];
  for (const item of lines) {
    const text = item === null ? "" : String(item);
    if (text === "" && (body.length === 0 || body[body.length - 1] === "")) continue;
    body.push(text);
  }
  while (body.length && body[body.length - 1] === "") body.pop();
  if (!body.length) return "";
  if (body.length === 1) return `${indent}/** ${body[0]} */\n`;
  const rendered = body.map((item) => `${indent} *${item ? " " + item : ""}`).join("\n");
  return `${indent}/**\n${rendered}\n${indent} */\n`;
}
/** First sentence of a description, cut at `limit`; the full text stays in the schema file. */
function summary(text, limit = 180) {
  const flat = String(text).split(/\s+/).join(" ");
  const match = /^(.+?[.!?])(\s|$)/.exec(flat);
  if (match && match[1].length <= limit) return [match[1]];
  return [flat.slice(0, limit).trimEnd() + (flat.length > limit ? "..." : "")];
}

class Generator {
  constructor(schemas, { fieldDescriptions = false } = {}) {
    this.schemas = schemas; // [{name, document}]
    this.fieldDescriptions = fieldDescriptions;
    this.currentSchemaId = "";
    this.definitions = new Map(); // $defs name -> schema
    this.models = []; // {name, schema, schemaIds[]}
    this.modelsBySchema = new Map();
    this.inlineNames = new Map();
    this.aliases = new Map();
    this.aliasOrder = [];
    this.names = new Set();
  }

  register() {
    for (const { name, document } of this.schemas) {
      const schemaId = document["x-schema-id"];
      for (const [defName, definition] of Object.entries(document.$defs || {})) {
        const known = this.definitions.get(defName);
        if (known && JSON.stringify(signature(known)) !== JSON.stringify(signature(definition))) {
          fail(`$defs.${defName} differs between schemas (${name})`);
        }
        if (!known) this.definitions.set(defName, definition);
      }
      this.currentSchemaId = schemaId;
      this.claim(document.title);
      this.modelFor(document, document.title, schemaId);
    }
    for (const [defName, definition] of this.definitions) {
      const schemaId = this.schemaIdOfDefinition(defName);
      if (definition.properties) {
        this.claim(defName);
        this.currentSchemaId = schemaId;
        this.modelFor(definition, defName, schemaId);
      } else {
        this.currentSchemaId = schemaId;
        this.aliasFor(definition, defName);
      }
    }
  }

  schemaIdOfDefinition(defName) {
    for (const { document } of this.schemas) {
      if (document.$defs && defName in document.$defs) return document["x-schema-id"];
    }
    return defName;
  }

  claim(name) {
    if (!IDENTIFIER.test(name)) fail(`${name} is not a usable type name`);
    if (this.aliases.has(name)) fail(`${name} is used both as a model name and as a type alias`);
    this.names.add(name);
  }

  modelFor(schema, name, schemaId) {
    const existing = this.modelsBySchema.get(schema);
    if (existing) {
      if (!existing.schemaIds.includes(schemaId)) existing.schemaIds.push(schemaId);
      return existing;
    }
    const known = this.models.find((model) => model.name === name);
    if (known) {
      if (JSON.stringify(signature(known.schema)) !== JSON.stringify(signature(schema))) {
        fail(`two different object schemas would both be named ${name}`);
      }
      if (!known.schemaIds.includes(schemaId)) known.schemaIds.push(schemaId);
      this.modelsBySchema.set(schema, known);
      return known;
    }
    this.claim(name);
    const model = { name, schema, schemaIds: [schemaId], lines: [] };
    this.modelsBySchema.set(schema, model);
    this.models.push(model);
    return model;
  }

  aliasFor(schema, name) {
    if (this.aliases.has(name)) return this.aliases.get(name);
    if (!schema.enum && !("const" in schema) && schema.type === undefined) {
      fail(`$defs.${name}: a definition without properties must be an enum, a const or a typed scalar`);
    }
    if (schema.enum || "const" in schema) {
      const extra = Object.keys(schema).filter((key) => !["const", "enum", "type", ...ANNOTATIONS].includes(key));
      if (extra.length) fail(`$defs.${name}: enum / const with constraints ${extra}`);
    }
    const expression = this.typeExpression(schema, `$defs.${name}`);
    this.aliases.set(name, expression);
    this.aliasOrder.push(name);
    return expression;
  }

  inlineModel(schema, where) {
    if (this.inlineNames.has(where)) return this.inlineNames.get(where);
    let name;
    const item = where.endsWith("[]");
    const base = item ? where.slice(0, -2) : where;
    if (typeof schema.title === "string" && IDENTIFIER.test(schema.title)) {
      name = schema.title;
    } else {
      const dot = base.lastIndexOf(".");
      const owner = dot === -1 ? "" : base.slice(0, dot);
      const field = dot === -1 ? base : base.slice(dot + 1);
      name = `${owner}${pascal(item ? singular(field) : field)}`;
    }
    // The schema an inline object belongs to is the schema of the model that owns the property.
    const ownerModel = this.models.find((item) => item.name === base.slice(0, base.lastIndexOf(".")));
    const schemaId = ownerModel ? ownerModel.schemaIds[0] : this.currentSchemaId;
    this.inlineNames.set(where, name);
    const model = this.modelFor(schema, name, schemaId);
    return model.name;
  }

  nullable(schema) {
    return schema.type !== undefined && asList(schema.type).includes("null");
  }

  typeExpression(schema, where) {
    if (schema.$ref) {
      const match = LOCAL_REF.exec(schema.$ref);
      if (!match) fail(`${where}: only a local $ref is supported`);
      const target = match[1];
      if (this.aliases.has(target)) return target;
      const definition = this.definitions.get(target);
      if (definition.properties) return this.modelFor(definition, target, this.schemaIdOfDefinition(target)).name;
      return this.aliasFor(definition, target);
    }
    if ("const" in schema) return literal(schema.const);
    if (schema.enum) return [...new Set(schema.enum.map(literal))].join(" | ");
    if (schema.anyOf || schema.oneOf) {
      const branches = [];
      for (const branch of schema.anyOf || schema.oneOf) {
        const expression = this.typeExpression(branch, where);
        if (!branches.includes(expression)) branches.push(expression);
      }
      return branches.join(" | ");
    }
    if (schema.properties) {
      const name = this.inlineModel(schema, where);
      return this.nullable(schema) ? `${name} | null` : name;
    }
    for (const item of asList(schema.allOf || [])) {
      if (!(item.not && item.not.pattern && Object.keys(item.not).length === 1)) {
        fail(`${where}: allOf member ${Object.keys(item)} is not supported`);
      }
    }
    if (schema.not && !(schema.not.pattern && Object.keys(schema.not).length === 1)) {
      fail(`${where}: not ${Object.keys(schema.not)} is not supported`);
    }
    const declared = schema.type === undefined ? [] : asList(schema.type).filter((item) => item !== "null");
    let expression;
    if (schema.type !== undefined && declared.length === 0) {
      expression = "null"; // `{"type": "null"}` is the JSON null, never "unknown"
    } else if (declared.length > 1) {
      expression = declared.map((item) => scalar(this, schema, item, where)).join(" | ");
    } else if (declared.length === 1) {
      expression = scalar(this, schema, declared[0], where);
    } else if ("additionalProperties" in schema) {
      expression = scalar(this, schema, "object", where);
    } else {
      const unknown = Object.keys(schema).filter((key) => ![...ANNOTATIONS, "type"].includes(key));
      if (unknown.length) fail(`${where}: keywords ${unknown} without a type`);
      expression = "unknown";
    }
    return this.nullable(schema) && expression !== "null" ? `${expression} | null` : expression;
  }

  propertyLines(model) {
    const schema = model.schema;
    const required = new Set(asList(schema.required || []));
    const lines = [];
    for (const [field, sub] of Object.entries(schema.properties || {})) {
      const expression = this.typeExpression(sub, `${model.name}.${field}`);
      const optional = !required.has(field);
      const tags = [...constraintTags(sub)];
      if (sub.$ref) {
        const target = LOCAL_REF.exec(sub.$ref)[1];
        tags.push(...constraintTags(this.definitions.get(target)));
      }
      // Field descriptions stay in the schemas (--field-descriptions adds them here).
      const description = this.fieldDescriptions
        ? (sub.description || sub.title || (sub.$ref ? this.definitions.get(LOCAL_REF.exec(sub.$ref)[1]).description : undefined))
        : undefined;
      const doc = [];
      if (description) doc.push(...summary(description));
      doc.push(null);
      doc.push(...tags);
      // docBlock ends with a newline while the lines are joined with newlines: trim it, skip empties.
      const block = docBlock(doc, "    ");
      if (block) lines.push(block.replace(/\n$/, ""));
      lines.push(`    ${field}${optional ? "?" : ""}: ${expression};`);
    }
    return lines;
  }

  dependencies(model) {
    const names = [];

    const visit = (node, key) => {
      if (Array.isArray(node)) {
        node.forEach((item) => visit(item, key));
        return;
      }
      if (!node || typeof node !== "object") return;
      if (node.$ref) {
        const match = LOCAL_REF.exec(node.$ref);
        if (match && this.definitions.get(match[1])?.properties) {
          const dependency = this.models.find((item) => item.schema === this.definitions.get(match[1]));
          if (dependency && dependency !== model && !names.includes(dependency.name)) names.push(dependency.name);
        }
      }
      for (const [childKey, value] of Object.entries(node)) {
        if (childKey !== "$defs") visit(value, childKey);
      }
    };
    visit(model.schema);
    return names;
  }

  orderedModels() {
    const order = [];
    const visiting = new Set();

    const visit = (model) => {
      if (order.includes(model)) return;
      if (visiting.has(model.name)) fail(`circular model reference through ${model.name}`);
      visiting.add(model.name);
      for (const name of this.dependencies(model).sort()) {
        visit(this.models.find((item) => item.name === name));
      }
      visiting.delete(model.name);
      order.push(model);
    };
    for (const model of [...this.models].sort((a, b) => a.name.localeCompare(b.name))) visit(model);
    return order;
  }

  render() {
    this.register();
    const files = schemaFiles();
    const out = [];
    out.push("/* GENERATED - do not edit.");
    out.push(" *");
    out.push(" * TypeScript declarations of the contracts source (RPH/contracts/schemas/*.schema.json).");
    out.push(" * Generator: packages/acp-contracts/tools/generate_ts.mjs (acp-contracts 0.1.0, dependency-free, deterministic).");
    out.push(" * Regenerate: node packages/acp-contracts/tools/generate_ts.mjs");
    out.push(" * Zero-diff gate: packages/acp-contracts/tests/test_acp_contracts_generated.py regenerates this file");
    out.push(" * and compares bytes.  Never edit it by hand; edit the schemas.");
    out.push(" *");
    out.push(" * STRUCTURAL TYPES ONLY.  Constraints (@pattern, @minLength, ...), the closed-ness of an object");
    out.push(' * (@additionalProperties forbid) and cross-field rules (@rule) are documentation: TypeScript cannot');
    out.push(" * express them and never validates.  Validate with acp_contracts.models (Python) or a JSON Schema");
    out.push(" * validator before trusting a value.  TypeScript never normalises scientific data.");
    out.push(" *");
    out.push(" * Source SHA-256 at generation time (LF-normalised text of each source file):");
    for (const file of files) out.push(` *   ${path.basename(file).padEnd(46)} ${sha256File(file)}`);
    out.push(" */");
    out.push("");
    // Inline object models (an object with properties written inside a property) are only
    // discovered while property types are evaluated: run discovery passes until the model
    // list is stable, otherwise such a model would be referenced but never declared.
    let models = [];
    for (let round = 0; round < 16; round++) {
      const next = this.orderedModels();
      if (next.length === models.length) break;
      models = next;
      for (const model of models) this.propertyLines(model);
    }
    out.push("// -- enum and scalar definitions (shared verbatim between schemas) ------------------");
    out.push("");
    for (const name of this.aliasOrder) {
      const tags = constraintTags(this.definitions.get(name));
      // The type name IS the schema name; only its constraints need a comment.
      const block = docBlock(tags, "");
      if (block) out.push(block.replace(/\n$/, ""));
      out.push(`export type ${name} = ${this.aliases.get(name)};`);
      out.push("");
    }
    out.push("// -- models: `field?: T` = optional and non-nullable, `field: T | null` = required and nullable ---");
    out.push("");
    for (const model of models) {
      const schema = model.schema;
      const extra = schema.additionalProperties === false
        ? "@additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)"
        : "@additionalProperties allow -- unknown fields are tolerated on read by the schema";
      const doc = [];
      // The first sentence of the description; the full text stays in the schema file.
      if (schema.description) doc.push(...summary(schema.description));
      doc.push(null);
      doc.push(`Schemas: ${model.schemaIds.join(", ")}`);
      doc.push(extra);
      doc.push(...ruleTags(schema));
      const block = docBlock(doc, "");
      if (block) out.push(block.replace(/\n$/, ""));
      out.push(`export interface ${model.name} {`);
      out.push(...this.propertyLines(model));
      out.push("}");
      out.push("");
    }
    return `${out.join("\n")}\n`;
  }
}

function literal(value) {
  if (value === null) return "null";
  return JSON.stringify(value);
}

function scalar(generator, schema, kind, where) {
  if (kind === "string") return "string";
  if (kind === "integer" || kind === "number") return "number";
  if (kind === "boolean") return "boolean";
  if (kind === "null") return "null";
  if (kind === "array") {
    return schema.items ? `${maybeParen(generator.typeExpression(schema.items, `${where}[]`))}[]` : "unknown[]";
  }
  if (kind === "object") {
    if (schema.properties) fail(`${where}: an object with properties inside a union is not supported`);
    const value = schema.additionalProperties === undefined ? true : schema.additionalProperties;
    return value === true ? "Record<string, unknown>" : `Record<string, ${generator.typeExpression(value, `${where}{}`)}>`;
  }
  fail(`${where}: type ${kind}`);
  return "never";
}

function maybeParen(expression) {
  // `A | B[]` would bind wrongly: parenthesise unions used as array items.
  return /[|]/.test(expression) && !/^(Record<|Array<)/.test(expression) ? `(${expression})` : expression;
}

function signature(node) {
  if (Array.isArray(node)) return node.map(signature);
  if (node && typeof node === "object") {
    const out = {};
    for (const key of Object.keys(node).sort()) {
      if (!NON_STRUCTURAL.has(key)) out[key] = signature(node[key]);
    }
    return out;
  }
  return node;
}

function generate({ fieldDescriptions = false } = {}) {
  const schemas = schemaFiles().map((file) => ({ name: path.basename(file), document: JSON.parse(fs.readFileSync(file, "utf8")) }));
  return new Generator(schemas, { fieldDescriptions }).render();
}

function main(argv) {
  const args = argv.slice(2);
  const check = args.includes("--check");
  const fieldDescriptions = args.includes("--field-descriptions");
  const outIndex = args.indexOf("--out");
  const target = outIndex === -1 ? OUTPUT : path.join(args[outIndex + 1], "acp_contracts.d.ts");
  const text = generate({ fieldDescriptions });
  if (check) {
    const current = fs.existsSync(target) ? fs.readFileSync(target, "utf8") : null;
    if (current === text) return 0;
    process.stderr.write(`stale: ${target} differs from the schemas; regenerate it\n`);
    return 1;
  }
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.writeFileSync(target, text, { encoding: "utf8" });
  return 0;
}

process.exit(main(process.argv));
