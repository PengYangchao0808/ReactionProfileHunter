#!/usr/bin/env node
// Cross-language oracle for `acp.canonical-json.v1+sha256` (independent of the Python kernel).
//
//     node packages/acp-contracts/tools/canonical_oracle.mjs <vectors.json> [more.json ...]
//
// Dev-time verification tool, dependency-free (Node core modules only).  It reads the golden
// vector files of RPH/contracts/vectors and prints one JSON object:
//
//     { "hash_algorithm": "acp.canonical-json.v1+sha256",
//       "files": { "<file>": { "<vector id>": { "canonical_utf8": "...", "sha256": "..." }
//                                          | { "error": "<CanonicalizationError code>" } } } }
//
// packages/acp-contracts/tests/test_acp_contracts_vectors.py runs it when Node is available and
// requires the Python result and this result to be identical for every vector, rejection codes
// included.  That is the cross-language equality gate of runbook T04-A.  A vector without
// `input_json` / `expected` (a crosswalk row) is skipped; crosswalk RESULTS reach the oracle
// through the `crosswalk_result.*` vectors of canonical.v1.json.
//
// JSON text is parsed with a small lexical parser so that `1` and `1.0` stay distinguishable
// (JSON.parse cannot tell them apart), integers beyond 2^53-1 keep their digits, and the
// non-standard tokens NaN / Infinity / -Infinity are accepted as inputs (Python's json.loads
// accepts them too) so the rejection paths can be compared.

import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { fileURLToPath } from "node:url";

const HASH_ALGORITHM = "acp.canonical-json.v1+sha256";
const MAX_SAFE_INTEGER = BigInt(2 ** 53 - 1);
const LONE_SURROGATE = /[\uD800-\uDFFF]/u;
const SHORT_ESCAPES = new Map([
  ['"', '\\"'],
  ["\\", "\\\\"],
  ["\b", "\\b"],
  ["\t", "\\t"],
  ["\n", "\\n"],
  ["\f", "\\f"],
  ["\r", "\\r"],
]);
const NUMBER = /^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/;

class CanonicalizationError extends Error {
  constructor(code, message) {
    super(`${code}: ${message}`);
    this.code = code;
  }
}

// -- lexical JSON parser ------------------------------------------------------

class Parser {
  constructor(text) {
    this.text = text;
    this.index = 0;
  }

  error(message) {
    throw new SyntaxError(`${message} at offset ${this.index}`);
  }

  skipWhitespace() {
    while (this.index < this.text.length && /[\x20\t\n\r]/.test(this.text[this.index])) this.index += 1;
  }

  parseDocument() {
    const value = this.parseValue();
    this.skipWhitespace();
    if (this.index !== this.text.length) this.error("trailing characters");
    return value;
  }

  parseValue() {
    this.skipWhitespace();
    const char = this.text[this.index];
    if (char === "{") return this.parseObject();
    if (char === "[") return this.parseArray();
    if (char === '"') return { k: "str", v: this.parseString() };
    if (this.text.startsWith("null", this.index)) {
      this.index += 4;
      return { k: "null" };
    }
    if (this.text.startsWith("true", this.index)) {
      this.index += 4;
      return { k: "true" };
    }
    if (this.text.startsWith("false", this.index)) {
      this.index += 5;
      return { k: "false" };
    }
    if (this.text.startsWith("NaN", this.index)) {
      this.index += 3;
      return { k: "float", v: NaN };
    }
    if (this.text.startsWith("Infinity", this.index)) {
      this.index += 8;
      return { k: "float", v: Infinity };
    }
    if (this.text.startsWith("-Infinity", this.index)) {
      this.index += 9;
      return { k: "float", v: -Infinity };
    }
    const match = NUMBER.exec(this.text.slice(this.index));
    if (match && match[0]) return this.parseNumber(match[0]);
    this.error("unexpected character");
    return null;
  }

  parseNumber(literal) {
    this.index += literal.length;
    if (/[.eE]/.test(literal)) return { k: "float", v: Number(literal) };
    const exact = BigInt(literal);
    if (exact > MAX_SAFE_INTEGER || exact < -MAX_SAFE_INTEGER) return { k: "bigint", d: literal };
    return { k: "int", n: Number(exact) };
  }

  parseArray() {
    this.index += 1;
    const items = [];
    this.skipWhitespace();
    if (this.text[this.index] === "]") {
      this.index += 1;
      return { k: "arr", items };
    }
    for (;;) {
      items.push(this.parseValue());
      this.skipWhitespace();
      const char = this.text[this.index];
      if (char === ",") {
        this.index += 1;
        continue;
      }
      if (char === "]") {
        this.index += 1;
        return { k: "arr", items };
      }
      this.error("expected , or ]");
    }
  }

  parseObject() {
    this.index += 1;
    const entries = [];
    this.skipWhitespace();
    if (this.text[this.index] === "}") {
      this.index += 1;
      return { k: "obj", entries };
    }
    for (;;) {
      this.skipWhitespace();
      if (this.text[this.index] !== '"') this.error("expected a string key");
      const key = this.parseString();
      this.skipWhitespace();
      if (this.text[this.index] !== ":") this.error("expected :");
      this.index += 1;
      entries.push([key, this.parseValue()]);
      this.skipWhitespace();
      const char = this.text[this.index];
      if (char === ",") {
        this.index += 1;
        continue;
      }
      if (char === "}") {
        this.index += 1;
        return { k: "obj", entries };
      }
      this.error("expected , or }");
    }
  }

  parseString() {
    this.index += 1; // opening quote
    let out = "";
    for (;;) {
      if (this.index >= this.text.length) this.error("unterminated string");
      const char = this.text[this.index++];
      if (char === '"') return out;
      if (char === "\\") {
        const escape = this.text[this.index++];
        if (escape === undefined) this.error("unterminated escape");
        if (escape === "u") {
          const hex = this.text.slice(this.index, this.index + 4);
          if (!/^[0-9a-fA-F]{4}$/.test(hex)) this.error("bad \\u escape");
          this.index += 4;
          out += String.fromCharCode(parseInt(hex, 16));
        } else {
          const simple = { '"': '"', "\\": "\\", "/": "/", b: "\b", f: "\f", n: "\n", r: "\r", t: "\t" }[escape];
          if (simple === undefined) this.error("bad escape");
          out += simple;
        }
      } else if (char.charCodeAt(0) < 0x20) {
        this.error("control character in string");
      } else {
        out += char;
      }
    }
  }
}

// -- canonicalization (acp.canonical-json.v1) ---------------------------------

function compareCodePoints(left, right) {
  const a = left[Symbol.iterator]();
  const b = right[Symbol.iterator]();
  for (;;) {
    const x = a.next();
    const y = b.next();
    if (x.done && y.done) return 0;
    if (x.done) return -1;
    if (y.done) return 1;
    if (x.value.codePointAt(0) !== y.value.codePointAt(0)) return x.value.codePointAt(0) - y.value.codePointAt(0);
  }
}

function stringText(text) {
  if (LONE_SURROGATE.test(text)) {
    throw new CanonicalizationError("invalid_string", "string is not well-formed Unicode (surrogate code point)");
  }
  let out = '"';
  for (const char of text) {
    const escaped = SHORT_ESCAPES.get(char);
    if (escaped !== undefined) {
      out += escaped;
    } else {
      const code = char.codePointAt(0);
      out += code < 0x20 ? `\\u${code.toString(16).padStart(4, "0")}` : char;
    }
  }
  return `${out}"`;
}

function floatText(value) {
  if (!Number.isFinite(value)) {
    throw new CanonicalizationError("non_finite_number", `NaN and Infinity are not JSON numbers: ${value}`);
  }
  if (value === 0) return Object.is(value, -0) ? "-0.0" : "0.0";
  // String(number) IS the ECMAScript Number::toString shortest round-trip form.
  let text = String(Math.abs(value));
  if (!/[.eE]/.test(text)) text += ".0"; // a float never looks like an integer
  return value < 0 ? `-${text}` : text;
}

export function canonicalText(node) {
  switch (node.k) {
    case "null":
      return "null";
    case "true":
      return "true";
    case "false":
      return "false";
    case "str":
      return stringText(node.v);
    case "int":
      return String(node.n);
    case "bigint":
      throw new CanonicalizationError(
        "integer_out_of_range",
        `integer ${node.d} is outside +/-${MAX_SAFE_INTEGER}; this protocol rejects it instead of rounding it`,
      );
    case "float":
      return floatText(node.v);
    case "arr":
      return `[${node.items.map(canonicalText).join(",")}]`;
    case "obj": {
      const keys = node.entries.map(([key]) => key).sort(compareCodePoints);
      const members = new Map(node.entries);
      return `{${keys.map((key) => `${stringText(key)}:${canonicalText(members.get(key))}`).join(",")}}`;
    }
    default:
      throw new CanonicalizationError("unsupported_type", `unknown node kind ${node.k}`);
  }
}

export function canonicalize(text) {
  return canonicalText(new Parser(text).parseDocument());
}

// -- oracle CLI ---------------------------------------------------------------

function resultFor(node) {
  try {
    const canonical = canonicalText(node);
    return { canonical_utf8: canonical, sha256: crypto.createHash("sha256").update(Buffer.from(canonical, "utf8")).digest("hex") };
  } catch (error) {
    if (error instanceof CanonicalizationError) return { error: error.code };
    throw error;
  }
}

function member(node, name) {
  if (!node || node.k !== "obj") throw new Error(`expected an object while looking for ${name}`);
  for (const [key, value] of node.entries) if (key === name) return value;
  return undefined;
}

function evaluate(file) {
  const root = new Parser(fs.readFileSync(file, "utf8")).parseDocument();
  const vectors = member(root, "vectors");
  if (!vectors || vectors.k !== "arr") throw new Error(`${file}: no "vectors" array`);
  const results = {};
  for (const vector of vectors.items) {
    const id = member(vector, "id").v;
    const inputJson = member(vector, "input_json");
    // A vector is canonicalized when it carries JSON text (`input_json`) or an embedded
    // object (`expected`); crosswalk rows carry neither and are skipped here (their three
    // `crosswalk_result.*` results are pinned as canonical vectors instead).
    const node = inputJson ? new Parser(inputJson.v).parseDocument() : member(vector, "expected");
    if (node === undefined) continue;
    results[id] = resultFor(node);
  }
  return results;
}

function main(argv) {
  const files = argv.slice(2);
  if (!files.length) {
    process.stderr.write("usage: canonical_oracle.mjs <vectors.json> [more.json ...]\n");
    return 2;
  }
  const out = { hash_algorithm: HASH_ALGORITHM, node: process.version, files: {} };
  for (const file of files) out.files[path.basename(file)] = evaluate(path.resolve(file));
  process.stdout.write(`${JSON.stringify(out)}\n`);
  return 0;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  process.exit(main(process.argv));
}
