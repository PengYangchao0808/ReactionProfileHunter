from copy import deepcopy
import json

from rph_preparation import (
    compile_batch, compile_reaction, expand_graph, get_reachable_markings, preview_electron_flow, validate_graph,
)
from rph_preparation.cli import main
from rph_preparation.provider_results import mapped_provider_input, normalize_bookkeeper_step, normalize_flower_matrix


def _record(reactants):
    return {"reaction_id": "example", "reviewed": True, "reactants": reactants}


def test_blind_chemistry_and_reference_inventory_are_invariant():
    record = _record(["C[N+]([O-])=C", "C=CC", {"smiles": "O", "role": "solvent"}])
    blind = compile_reaction({**record, "observations": {"yield": 0.12}})
    explained = compile_reaction({**record, "observations": {"yield": 0.91}}, {"mode": "explain"})
    permuted = compile_reaction({**record, "reactants": list(reversed(record["reactants"]))})
    assert validate_graph(blind)["valid"]
    assert validate_graph(explained)["valid"]
    assert blind["graph_id"] == explained["graph_id"] == permuted["graph_id"]
    assert blind["transitions"] == explained["transitions"] == permuted["transitions"]
    assert "observations" not in blind
    assert explained["observations"] == {"yield": 0.91}
    assert len(blind["transitions"]) == 4
    water = next(sid for sid, member in blind["species"].items() if member["smiles"] == "O")
    ts_intents = [intent for intent in blind["compute_intents"] if intent["kind"] == "ts_search"]
    assert len(ts_intents) == 4
    assert all(i["reference_groups"][0]["bystanders"] == {water: 1} for i in ts_intents)
    assert all(len(i["atom_map"]) == 18 for i in ts_intents)


def test_condensation_requires_explicit_water_and_yields_depth_witness():
    graph = compile_reaction(_record(["CNO", "O=CC", "C=C"]))
    assert validate_graph(graph)["valid"]
    activation = next(step for step in graph["transitions"].values() if step["rule_id"].startswith("activation."))
    assert any(graph["species"][sid]["smiles"] == "O" for sid in activation["outputs"].values())
    assert all(intent.get("step_id") != activation["step_id"] for intent in graph["compute_intents"])
    results = get_reachable_markings(graph)
    assert any(len(item["witness"]) == 2 and item["witness"][0] == activation["step_id"]
               for item in results["markings"])
    bounded = get_reachable_markings(graph, bounds={"reachability_depth": 0})
    assert bounded["frontier"] and not bounded["exhaustive_for_graph"]
    assert any("NOT_REACHED_WITHIN_BOUND" in value.values() for value in bounded["transitions"].values())


def _sn2():
    graph = compile_reaction(_record(["[Cl-]", "CBr"]))
    chloride = next(key for key, species in graph["species"].items() if species["smiles"] == "[Cl-]")
    organic = next(key for key, species in graph["species"].items() if species["smiles"] == "CBr")
    atoms = {atom["element"]: ["r1", atom["atom_id"]] for atom in graph["species"][organic]["atoms"]}
    anion, carbon, bromine = ["r0", 0], atoms["C"], atoms["Br"]
    def endpoint(*refs):
        return {"kind": "atom" if len(refs) == 1 else "bond", "atoms": list(refs)}
    proposal = {
        "schema_version": "rph.electron_flow_proposal.v1", "starting_graph": graph["graph_id"],
        "source": "llm", "representation": "native_moves",
        "steps": [{
            "participant_slots": {"r0": chloride, "r1": organic}, "reversible": True,
            "moves": [
                {"source": endpoint(anion), "target": endpoint(anion, carbon), "electrons": 2},
                {"source": endpoint(carbon, bromine), "target": endpoint(bromine), "electrons": 2},
            ],
        }],
    }
    return graph, proposal


def test_electron_flow_expands_atomically_and_keeps_revision_bound():
    graph, proposal = _sn2()
    original = deepcopy(graph)
    preview = preview_electron_flow(graph, proposal)
    expanded = expand_graph(graph, proposal)
    assert graph == original and preview["valid"] and preview["graph_id"] == expanded["graph_id"]
    assert validate_graph(expanded)["valid"]
    step = next(iter(expanded["transitions"].values()))
    assert {expanded["species"][sid]["smiles"] for sid in step["outputs"].values()} == {"CCl", "[Br-]"}
    assert get_reachable_markings(expanded)["transitions"][step["step_id"]]["reverse"] == "REACHABLE"
    assert preview_electron_flow(expanded, proposal)["diagnostics"][0]["code"] == "PROPOSAL_BASE_MISMATCH"
    proposal["steps"].append(proposal["steps"][0])
    assert not preview_electron_flow(graph, proposal)["valid"]
    assert graph == original
    forged = deepcopy(expanded)
    path = next(iter(forged["transitions"].values()))["paths"][0]
    path["electron_flow"]["moves"].pop()
    assert not validate_graph(forged)["valid"]


def test_external_provider_results_replay_same_explicit_substitution():
    graph, native = _sn2()
    slots = native["steps"][0]["participant_slots"]
    provider_map = mapped_provider_input(graph, slots)["atom_map"]
    numbers = {tuple(ref): number for number, ref in provider_map.items()}
    symbols = {
        number: graph["species"][slots[slot]]["atoms"][index]["element"]
        for number, (slot, index) in provider_map.items()
    }
    cl, c, br = (next(number for number, element in symbols.items() if element == target) for target in ("Cl", "C", "Br"))
    hydrogens = [number for number, element in symbols.items() if element == "H"]
    mapped = f"[Cl:{cl}][C:{c}]" + "".join(f"([H:{h}])" for h in hydrogens) + f".[Br-:{br}]"
    candidate = {
        "mapped_smiles": mapped,
        "arrows": [
            f"Electron({cl}) -> Electron({cl}, {c})",
            f"Electron({c}, {br}) -> Electron({br})",
        ] * 2,
    }
    metadata = {"model_revision": "synthetic-fixture", "checkpoint_id": "synthetic-fixture"}
    bookkeeper = normalize_bookkeeper_step(graph, slots, provider_map, candidate, **metadata)
    assert preview_electron_flow(graph, bookkeeper)["valid"]
    before = [[0] * len(symbols) for _ in symbols]
    before[cl - 1][cl - 1], before[br - 1][br - 1] = 8, 6
    for slot, sid in slots.items():
        for bond in graph["species"][sid]["bonds"]:
            i, j = (numbers[slot, index] - 1 for index in bond["atoms"])
            before[i][j] = before[j][i] = bond["order"]
    after = deepcopy(before)
    after[c - 1][cl - 1] = after[cl - 1][c - 1] = 1
    after[c - 1][br - 1] = after[br - 1][c - 1] = 0
    after[cl - 1][cl - 1], after[br - 1][br - 1] = 6, 8
    flower = normalize_flower_matrix(graph, slots, provider_map, before, after, **metadata)
    assert flower["representation"] == "net_edits_only"
    assert preview_electron_flow(graph, flower)["valid"]
    assert flower["steps"][0]["net_edits"] == bookkeeper["steps"][0]["net_edits"]


def test_compute_keys_separate_declared_environments():
    record = _record(["C[N+]([O-])=C", "C=C"])
    gas = compile_reaction({**record, "conditions": {"atmosphere": "argon"}})
    solvent = compile_reaction({
        **record, "conditions": {"solvent": "DMF", "temperature": {"value": 42, "yield": 88}},
    })
    assert gas["initial_marking"] == solvent["initial_marking"]
    assert solvent["context"]["conditions"] == {"temperature": {"value": 42}, "solvent": "DMF"}
    assert {x["intent_id"] for x in gas["compute_intents"]}.isdisjoint(
        {x["intent_id"] for x in solvent["compute_intents"]}
    )


def test_candidate_bound_and_failed_rows_are_auditable():
    record = _record(["C[N+]([O-])=C", "C=CC"])
    batch = compile_batch([record, {"reviewed": False}], {"max_candidates": 1})
    assert batch["counts"] == {"ready": 0, "partial": 1, "failed": 1}
    coverage = batch["records"][0]["graph"]["coverage"]
    assert coverage["truncated"] and coverage["frontier"]
    graph = compile_reaction(record)
    step = next(iter(graph["transitions"].values()))
    step["atom_map"][1]["target"] = step["atom_map"][0]["target"]
    assert validate_graph(graph)["diagnostics"][0]["code"] == "ATOM_MAP_INVALID"


def test_portable_cli_stages_and_verifies_mixed_batch(tmp_path, capsys):
    source = tmp_path / "records.jsonl"
    source.write_text(
        json.dumps(_record(["C[N+]([O-])=C", "C=CC"])) + "\n{syntax-error}\n", encoding="utf-8",
    )
    output = tmp_path / "stage"
    assert main(["run", "--input", str(source), "--output", str(output), "--json"]) == 3
    envelope = json.loads(capsys.readouterr().out)
    manifest_path = output / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert envelope["data"]["counts"] == {"ready": 1, "partial": 0, "failed": 1}
    assert manifest["records"][1]["diagnostics"][0]["code"] == "INVALID_JSON"
    assert main(["verify", "--manifest", str(manifest_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["valid"]
    graph_path = output / manifest["artifacts"][0]["path"]
    graph_path.write_bytes(graph_path.read_bytes() + b" ")
    assert main(["verify", "--manifest", str(manifest_path), "--json"]) == 3
    assert json.loads(capsys.readouterr().out)["data"]["diagnostics"][0]["code"] == "DIGEST_MISMATCH"


def test_portable_cli_refuses_service_root(tmp_path, capsys):
    protected = tmp_path / "protected"
    marker = protected / "service" / "service.lock"
    marker.parent.mkdir(parents=True)
    marker.touch()
    output = protected / "out"
    assert main(["run", "--input", "ignored.jsonl", "--output", str(output), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "forbidden_writer"
    assert not output.exists()
