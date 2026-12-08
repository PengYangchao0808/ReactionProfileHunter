"""Experimental reverse SE-GSM/GFN2 pilot; never publishes a validated QC asset.

Requires a RPH product XYZ in the exact RDKit AddHs(mapped_smiles) atom order,
and an independently recorded SHA256. pyGSM xTB_lot at the audited upstream
revision does not propagate UHF to Calculator: closed-shell only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import time


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frames(path: Path) -> list[tuple[list[str], list[tuple[float, float, float]]]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    result = []
    i = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        n = int(lines[i])
        if n <= 0 or i + n + 2 > len(lines):
            raise ValueError(f"truncated/invalid XYZ: {path}")
        symbols, coords = [], []
        for line in lines[i + 2:i + 2 + n]:
            fields = line.split()
            if len(fields) < 4:
                raise ValueError(f"invalid XYZ coordinate: {path}")
            xyz = tuple(float(x) for x in fields[1:4])
            if not all(math.isfinite(x) for x in xyz):
                raise ValueError(f"nonfinite XYZ: {path}")
            symbols.append(fields[0])
            coords.append(xyz)
        result.append((symbols, coords))
        i += n + 2
    if not result:
        raise ValueError(f"empty XYZ: {path}")
    return result


def reverse_drives(step: dict, map_to_index: dict[int, int]) -> list[tuple[str, int, int]]:
    """Reverse graph edits; indices in this return value are pyGSM's 1-based indices.

    Bond-order changes are not geometric ADD/BREAK operations. GFN2 determines
    electronic bond-order changes; reject a path without geometric edits.
    """
    drives = []
    seen = set()
    for edit in step.get("bond_edits", []):
        op = edit["op"]
        if op == "change_order":
            continue
        if op not in {"form", "break"}:
            raise ValueError(f"unsupported edit {op!r}")
        a, b = int(edit["a"]), int(edit["b"])
        if a == b or a not in map_to_index or b not in map_to_index:
            raise ValueError("invalid/unmapped driving bond")
        i, j = sorted((map_to_index[a] + 1, map_to_index[b] + 1))
        if (i, j) in seen:
            raise ValueError("duplicate or contradictory driving bond")
        seen.add((i, j))
        drives.append(("BREAK" if op == "form" else "ADD", i, j))
    if not drives:
        raise ValueError("no geometric driving coordinates")
    return drives


def product_inputs(graph: dict, step_id: str, xyz: Path):
    from rdkit import Chem

    steps = [s for s in graph["steps"] if str(s["step_id"]) == step_id]
    if len(steps) != 1:
        raise ValueError("step_id must identify exactly one step")
    step = steps[0]
    if len(step.get("products", [])) != 1:
        raise ValueError("pilot requires a single product species")
    species = {str(s["species_id"]): s for s in graph["species"]}
    product = species[str(step["products"][0])]
    charge = int(product.get("charge", 0))
    if int(product.get("multiplicity", 1)) != 1:
        raise ValueError("open-shell xTB_lot is not supported by this pilot")
    mol = Chem.MolFromSmiles(product["mapped_smiles"])
    if mol is None or len(Chem.GetMolFrags(mol)) != 1:
        raise ValueError("product must be a valid single-fragment molecule")
    mol = Chem.AddHs(mol)
    if sum(a.GetFormalCharge() for a in mol.GetAtoms()) != charge:
        raise ValueError("product charge inconsistent with mapped SMILES")
    if (sum(a.GetAtomicNum() for a in mol.GetAtoms()) - charge) % 2:
        raise ValueError("closed-shell pilot requires an even electron count")
    if sum(a.GetNumRadicalElectrons() for a in mol.GetAtoms()):
        raise ValueError("radical product not supported")
    symbols = [a.GetSymbol() for a in mol.GetAtoms()]
    f = frames(xyz)
    if len(f) != 1 or f[0][0] != symbols:
        raise ValueError("product XYZ must be a single frame in RPH/RDKit AddHs order")
    maps = [a.GetAtomMapNum() for a in mol.GetAtoms() if a.GetAtomMapNum()]
    if len(maps) != len(set(maps)):
        raise ValueError("duplicate atom map")
    index = {a.GetAtomMapNum(): a.GetIdx() for a in mol.GetAtoms() if a.GetAtomMapNum()}
    drives = reverse_drives(step, index)
    for op, i, j in drives:
        bond = mol.GetBondBetweenAtoms(i - 1, j - 1)
        if (op == "BREAK") != (bond is not None):
            raise ValueError("reverse driving coordinate contradicts product graph")
        if op == "BREAK" and math.dist(f[0][1][i-1], f[0][1][j-1]) > 2.5:
            raise ValueError("product BREAK bond already stretched")
    return product, charge, drives, symbols


def run(args: argparse.Namespace) -> dict:
    source = args.product.resolve()
    actual_hash = sha256(source)
    if actual_hash != args.product_sha256.lower():
        raise ValueError("product geometry SHA256 mismatch")
    graph = json.loads(args.graph.read_text(encoding="utf-8"))
    product, charge, drives, symbols = product_inputs(graph, args.step_id, source)
    exe = shutil.which(args.gsm)
    if not exe and not args.prepare_only:
        raise FileNotFoundError(f"pyGSM executable not found: {args.gsm}")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(source, out / "product.xyz")
    (out / "isomers.txt").write_text(
        "".join(f"{op} {i} {j}\n" for op, i, j in drives), encoding="utf-8"
    )
    command = [
        exe or args.gsm, "-xyzfile", "product.xyz", "-isomers", "isomers.txt",
        "-mode", "SE_GSM", "-package", "xTB_lot", "-xTB_Hamiltonian", "GFN2-xTB",
        "-coordinate_type", "DLC", "-charge", str(charge), "-multiplicity", "1",
        "-ID", "0", "-num_nodes", str(args.nodes), "-max_gsm_iters", str(args.iterations),
        "-max_opt_steps", str(args.node_steps), "-nproc", "1", "-mp_cores", "1",
        "-reactant_geom_fixed", "-only_climb",
    ]
    manifest = {
        "schema": "rph_reverse_gsm_pilot.v1", "status": "prepared",
        "step_id": args.step_id, "product_species_id": product["species_id"],
        "product_sha256": actual_hash, "graph_sha256": sha256(args.graph),
        "atom_order": "RPH RDKit AddHs order (caller attested)",
        "direction": "product_to_reactants", "method": "GFN2-xTB",
        "charge": charge, "multiplicity": 1, "driving_coordinates": drives,
        "command": command, "threads": args.threads, "timeout_seconds": args.timeout,
        "validated_ts": False,
    }
    def write():
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    write()
    if args.prepare_only:
        return manifest
    start = time.monotonic()
    env = dict(os.environ)
    env.update({"OMP_NUM_THREADS": str(args.threads), "MKL_NUM_THREADS": str(args.threads),
                "OPENBLAS_NUM_THREADS": "1"})
    try:
        with (out / "gsm.log").open("w", encoding="utf-8") as log:
            completed = subprocess.run(command, cwd=out, env=env, stdout=log,
                                       stderr=subprocess.STDOUT, timeout=args.timeout, check=False)
        manifest["returncode"] = completed.returncode
        if completed.returncode:
            raise RuntimeError(f"pyGSM exited {completed.returncode}")
        ts = out / "TSnode_0.xyz"
        path = out / "opt_converged_000.xyz"
        ts_frames, path_frames = frames(ts), frames(path)
        if len(ts_frames) != 1 or len(path_frames) < 3:
            raise ValueError("missing TS candidate or insufficient path nodes")
        if any(f[0] != symbols for f in ts_frames + path_frames):
            raise ValueError("path atom order/count changed")
        start_xyz, end_xyz = path_frames[0][1], path_frames[-1][1]
        if any(math.dist(a, b) > 1e-3 for a, b in zip(start_xyz, frames(source)[0][1])):
            raise ValueError("fixed starting product changed")
        distances = []
        for op, i, j in drives:
            d0 = math.dist(start_xyz[i-1], start_xyz[j-1])
            d1 = math.dist(end_xyz[i-1], end_xyz[j-1])
            distances.append({"op": op, "indices_1based": [i, j], "start_A": d0, "end_A": d1})
        manifest["drive_distances"] = distances
        if not all((d["end_A"] - d["start_A"] >= 0.3 if d["op"] == "BREAK"
                    else d["start_A"] - d["end_A"] >= 0.3) for d in distances):
            raise ValueError("path did not progress in every requested direction")
        manifest.update(status="candidate_only", ts_seed=ts.name, path=path.name,
                        path_nodes=len(path_frames), ts_seed_sha256=sha256(ts),
                        path_sha256=sha256(path))
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        manifest.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    finally:
        manifest["wall_seconds"] = time.monotonic() - start
        write()
    return manifest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--graph", type=Path, required=True)
    p.add_argument("--step-id", required=True)
    p.add_argument("--product", type=Path, required=True)
    p.add_argument("--product-sha256", required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--gsm", default="gsm")
    p.add_argument("--nodes", type=int, default=12)
    p.add_argument("--iterations", type=int, default=20)
    p.add_argument("--node-steps", type=int, default=8)
    p.add_argument("--threads", type=int, default=1)
    p.add_argument("--timeout", type=int, default=1800)
    p.add_argument("--prepare-only", action="store_true")
    args = p.parse_args()
    if args.nodes < 4 or min(args.iterations, args.node_steps, args.threads, args.timeout) < 1:
        p.error("invalid search budget")
    result = run(args)
    print(json.dumps(result, indent=2))
    return 1 if result["status"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
