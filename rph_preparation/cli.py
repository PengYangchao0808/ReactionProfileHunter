"""The rph-p CLI for independent, checksummed staging runs."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from rph_preparation import (
    __version__, compile_batch, expand_graph, find_reactive_sites, get_reachable_markings,
    preview_electron_flow, validate_graph,
)
from rph_preparation.grammar import RULES, RULESET_VERSION
from rph_preparation.graph import GRAPH_SCHEMA

MANIFEST_SCHEMA = "rph.preparation_manifest.v1"
ENVELOPE_SCHEMA = "rph.compute.envelope.v1"


class UsageError(ValueError):
    pass


class Parser(ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def _parser():
    parser = Parser(prog="rph-p", description="Compile reviewed chemistry to a ReactionGraph v2 staging artifact.")
    parser.add_argument("--json", action="store_true", help="print a single JSON response")
    subs = parser.add_subparsers(dest="command", required=True)
    capabilities = subs.add_parser("capabilities", help="inspect rules and optional features")
    run = subs.add_parser("run", help="compile reviewed JSON or JSONL records")
    run.add_argument("--input", required=True, type=Path)
    run.add_argument("--output", required=True, type=Path)
    run.add_argument("--mode", choices=("predict", "explain"), default="predict")
    run.add_argument("--config", type=Path)
    run.add_argument("--explore", choices=("electron-flow",))
    run.add_argument("--backend", choices=("flower", "bookkeeper"))
    run.add_argument("--on-model-unavailable", choices=("fail", "base"), default="fail")
    inspect = subs.add_parser("inspect", help="inspect topology, coverage and Petri reachability")
    inspect.add_argument("--scenario")
    sites = subs.add_parser("sites", help="list supported reactive sites")
    sites.add_argument("--species")
    sites.add_argument("--rule")
    apply = subs.add_parser("apply", help="replay a proposal and stage an expanded graph")
    apply.add_argument("--proposal", required=True, type=Path)
    apply.add_argument("--output", type=Path, help="omit to preview the proposal")
    verify = subs.add_parser("verify", help="validate a graph or staging manifest")
    target = verify.add_mutually_exclusive_group(required=True)
    target.add_argument("--graph", type=Path)
    target.add_argument("--manifest", type=Path)
    for command in (inspect, sites, apply):
        command.add_argument("--graph", required=True, type=Path)
    for command in (capabilities, run, inspect, sites, apply, verify):
        command.add_argument("--json", action="store_true", help="print a single JSON response")
    return parser


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _rows(path):
    if path.suffix.lower() not in {".jsonl", ".ndjson"}:
        value = _read(path)
        return value if isinstance(value, list) else value.get("records", [value]) if isinstance(value, dict) else [value]
    records = []
    with path.open(encoding="utf-8-sig") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                records.append({"_parse_error": f"line {line_number}: {exc.msg}"})
    return records


def _destination(root, relative):
    result = (root / relative).resolve()
    if not result.is_relative_to(root) or result == root:
        raise UsageError("artifact path must stay within the staging directory")
    return result


def _staging(path, write_guard):
    root = path.expanduser().resolve()
    if write_guard is not None:
        write_guard(root)
    else:
        # Every directory carrying the service marker is a managed data root
        # for the portable CLI, even if the service is temporarily offline.
        if any((parent / "service" / "service.lock").exists() for parent in (root, *root.parents)):
            raise UsageError("forbidden_writer: use a staging directory outside service-managed data")
    for child in ("manifest.json", "graphs"):
        target = root / child
        if target.is_symlink():
            raise UsageError(f"staging target may not be a symbolic link: {child}")
    manifest = root / "manifest.json"
    if manifest.exists():
        previous = _read(manifest)
        if not isinstance(previous, dict) or previous.get("schema_version") != MANIFEST_SCHEMA:
            raise UsageError("output already contains another workflow's manifest")
    return root


def _json_bytes(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()


def _atomic_write(target, payload):
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, prefix=".rph-p-", delete=False) as handle:
        staged = Path(handle.name)
        try:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.replace(staged, target)
        finally:
            handle.close()
            staged.unlink(missing_ok=True)


def _stage(root, batch, mode, diagnostics=None):
    artifacts, records = {}, []
    for entry in batch["records"]:
        row = {key: value for key, value in entry.items() if key != "graph"}
        if "graph" in entry:
            graph = entry["graph"]
            payload = _json_bytes(graph)
            sha = sha256(payload).hexdigest()
            relative = f"graphs/{sha}.json"
            target = _destination(root, relative)
            if target.exists():
                if target.read_bytes() != payload:
                    raise UsageError(f"existing artifact differs from its content address: {relative}")
            else:
                _atomic_write(target, payload)
            artifact_id = f"sha256_{sha}"
            artifacts[artifact_id] = {
                "artifact_id": artifact_id, "path": relative, "sha256": sha,
                "schema_version": GRAPH_SCHEMA, "graph_id": graph["graph_id"],
                "reaction_id": graph["provenance"]["reaction_id"],
            }
            row["artifact_id"] = artifact_id
        records.append(row)
    counts = batch["counts"]
    status = "failed" if not (counts["ready"] or counts["partial"]) else (
        "partial" if counts["partial"] or counts["failed"] or diagnostics else "ready"
    )
    manifest = {
        "schema_version": MANIFEST_SCHEMA, "mode": mode, "status": status,
        "software_version": __version__, "ruleset_version": RULESET_VERSION,
        "artifacts": list(artifacts.values()), "counts": counts, "records": records,
        "diagnostics": diagnostics or [],
    }
    destination = _destination(root, "manifest.json")
    _atomic_write(destination, _json_bytes(manifest))
    return {"manifest": str(destination), "status": status, "counts": counts, "diagnostics": manifest["diagnostics"]}


def _verify_manifest(path):
    manifest = _read(path)
    if not isinstance(manifest, dict) or manifest.get("schema_version") != MANIFEST_SCHEMA:
        raise UsageError("unsupported Preparation manifest version")
    root = path.resolve().parent
    artifacts = {}
    diagnostics = []
    for entry in manifest["artifacts"]:
        target = _destination(root, entry["path"])
        payload = target.read_bytes()
        sha = sha256(payload).hexdigest()
        artifact_id = entry["artifact_id"]
        if artifact_id in artifacts or sha != entry["sha256"] or artifact_id != f"sha256_{sha}":
            diagnostics.append({"code": "DIGEST_MISMATCH", "message": f"Invalid artifact digest: {entry['path']}"})
            continue
        graph = json.loads(payload)
        validation = validate_graph(graph)
        if not validation["valid"]:
            diagnostics.extend(validation["diagnostics"])
            continue
        if (
            graph["graph_id"] != entry["graph_id"] or graph["schema_version"] != entry["schema_version"]
            or graph["provenance"]["reaction_id"] != entry["reaction_id"]
            or graph["provenance"]["mode"] != manifest["mode"]
        ):
            diagnostics.append({"code": "MANIFEST_MISMATCH", "message": f"Artifact metadata mismatch: {entry['path']}"})
            continue
        artifacts[artifact_id] = entry
    counts = {"ready": 0, "partial": 0, "failed": 0}
    seen = set()
    for row in manifest["records"]:
        state = row["status"]
        if state not in counts:
            raise UsageError("invalid manifest record status")
        counts[state] += 1
        artifact_id = row.get("artifact_id")
        if state != "failed":
            seen.add(artifact_id)
            if artifact_id not in artifacts or row["reaction_id"] != artifacts[artifact_id]["reaction_id"]:
                diagnostics.append({"code": "MANIFEST_MISMATCH", "message": "Record has no verified artifact"})
        elif artifact_id is not None:
            diagnostics.append({"code": "MANIFEST_MISMATCH", "message": "Failed record references a graph"})
    if counts != manifest["counts"] or seen != artifacts.keys():
        diagnostics.append({"code": "MANIFEST_MISMATCH", "message": "Manifest records, artifacts, or counts do not agree"})
    return {"valid": not diagnostics, "artifacts": len(artifacts), "diagnostics": diagnostics}


def _run(args, write_guard):
    if bool(args.explore) != bool(args.backend):
        raise UsageError("--explore and --backend must be supplied together")
    notes = []
    if args.explore:
        message = f"{args.backend} inference requires an isolated provider and a normalized proposal"
        notes.append({"code": "MODEL_UNAVAILABLE", "message": message})
        if args.on_model_unavailable == "fail":
            return 4, {"diagnostics": notes}
    root = _staging(args.output, write_guard)
    config = _read(args.config) if args.config else {}
    if not isinstance(config, dict):
        raise UsageError("configuration must be an object")
    records = _rows(args.input)
    if not isinstance(records, list) or not records:
        raise UsageError("input must contain at least one record")
    batch = compile_batch(records, {**config, "mode": args.mode})
    for row, original in zip(batch["records"], records):
        if isinstance(original, dict) and "_parse_error" in original and row["status"] == "failed":
            row["diagnostics"] = [{"code": "INVALID_JSON", "message": str(original["_parse_error"])}]
    staged = _stage(root, batch, args.mode, notes)
    return (0 if staged["status"] == "ready" else 3), staged


def _dispatch(args, write_guard):
    if args.command == "capabilities":
        return 0, {
            "version": __version__, "schema_version": GRAPH_SCHEMA, "ruleset_version": RULESET_VERSION,
            "rewrite_backend": "rdkit", "model_inference": "external",
            "rules": [{key: rule[key] for key in ("rule_id", "phase", "source")} for rule in RULES],
        }
    if args.command == "run":
        return _run(args, write_guard)
    if args.command == "verify":
        result = _verify_manifest(args.manifest) if args.manifest else validate_graph(_read(args.graph))
        return (0 if result["valid"] else 3), result
    graph = _read(args.graph)
    checked = validate_graph(graph)
    if not checked["valid"]:
        return 3, checked
    if args.command == "sites":
        return 0, {"sites": find_reactive_sites(graph, args.species, args.rule)}
    if args.command == "inspect":
        return 0, {
            "graph_id": graph["graph_id"], "species": len(graph["species"]),
            "transitions": len(graph["transitions"]), "coverage": graph["coverage"],
            "diagnostics": graph["diagnostics"], "reachability": get_reachable_markings(graph, args.scenario),
        }
    proposal = _read(args.proposal)
    if args.output is None:
        result = preview_electron_flow(graph, proposal)
        return (0 if result["valid"] else 3), result
    root = _staging(args.output, write_guard)
    expanded = expand_graph(graph, proposal)
    state = expanded["coverage"]["status"]
    batch = {
        "records": [{"index": 1, "reaction_id": expanded["provenance"]["reaction_id"], "status": state, "graph": expanded}],
        "counts": {item: int(item == state) for item in ("ready", "partial", "failed")},
    }
    return 0, _stage(root, batch, expanded["provenance"]["mode"])


def main(argv=None, *, write_guard=None):
    raw = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in raw
    command = None
    try:
        args = _parser().parse_args(raw)
        command = args.command
        code, data = _dispatch(args, write_guard)
        label = {3: "scientific_partial_or_invalid", 4: "model_unavailable"}.get(code)
        message = {"3": "A record or graph is partial or invalid", "4": "Optional model unavailable"}.get(str(code))
    except (OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
        code, data, label, message = 2, None, "invalid_payload", str(exc)
        if "forbidden_writer:" in message:
            label = "forbidden_writer"
    error = None if code == 0 else {"code": label, "message": message, "retryable": code == 4, "details": {}}
    envelope = {
        "schema_version": ENVELOPE_SCHEMA, "command": command, "ok": code == 0,
        "exit_code": code, "request_id": None, "error": error, "data": data,
    }
    if as_json:
        print(_json_bytes(envelope).decode(), end="")
    elif error is None:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print(f"rph-p: {message}", file=sys.stderr)
        if data:
            print(json.dumps(data, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
