"""ReactionGraph construction and equivalence of labelled reaction instances."""

from collections import defaultdict

import networkx as nx

from rph_preparation.molecule import odd_permutation
from rph_preparation.network import stable_id

GRAPH_SCHEMA = "rph.reaction_graph.v2"


def identify_graph(graph):
    """Hash only immutable scientific topology and the declared system."""
    signature = {
        key: graph[key] for key in (
            "schema_version", "context", "species", "initial_marking", "inventory_scenarios",
        )
    }
    signature["transitions"] = {
        step_id: {
            **{key: value for key, value in step.items() if key != "paths"},
            "paths": [[path["path_id"], path.get("instance")] for path in step["paths"]],
        }
        for step_id, step in graph["transitions"].items()
    }
    return stable_id("rg", signature)


_DOUBLE_STEREO = {"STEREOZ": True, "STEREOCIS": True, "STEREOE": False, "STEREOTRANS": False}


def _its(step, species):
    """Pair reactant/product labels using a single full atom bijection."""
    after_to_before = {tuple(entry["target"]): tuple(entry["source"]) for entry in step["atom_map"]}
    graph = nx.Graph()
    table = {}
    atom_stereo, bond_stereo = {}, {}
    for side, slots in enumerate((step["inputs"], step["outputs"])):
        for slot, sid in slots.items():
            molecule = species[sid]
            index = {atom["atom_id"]: (slot, atom["atom_id"]) for atom in molecule["atoms"]}
            if side:
                index = {atom: after_to_before[ref] for atom, ref in index.items()}
            for atom in molecule["atoms"]:
                node = index[atom["atom_id"]]
                chiral = atom["chiral_tag"] != "CHI_UNSPECIFIED"
                label = (
                    sid, atom["element"], atom["isotope"], atom["formal_charge"],
                    atom["radical_electrons"], chiral,
                )
                if chiral:
                    atom_stereo[(side, node)] = (tuple(index[ref] for ref in atom["chiral_neighbors"]), atom["chiral_tag"])
                if side == 0:
                    table[node] = [label]
                else:
                    table[node].append(label)
            for bond in molecule["bonds"]:
                a, b = (index[atom] for atom in bond["atoms"])
                if not graph.has_edge(a, b):
                    graph.add_edge(a, b, labels=[None, None])
                geometry = bond["stereo"]
                if geometry in _DOUBLE_STEREO:
                    left, right = (index[atom] for atom in bond["stereo_atoms"])
                    bond_stereo[(side, frozenset((a, b)))] = ({a: left, b: right}, _DOUBLE_STEREO[geometry])
                    geometry = "specified_double"
                graph.edges[a, b]["labels"][side] = (bond["order"], geometry)
    for node, labels in table.items():
        graph.add_node(node, label=repr(labels))
    for a, b, labels in graph.edges(data="labels"):
        graph.edges[a, b]["label"] = repr(labels)
    # Evaluate local stereochemistry early. Disconnected methyl symmetries
    # then do not have to be exhausted before a wrong parity can be rejected.
    stereo_nodes = {node for _, node in atom_stereo}
    stereo_nodes.update(node for _, nodes in bond_stereo for node in nodes)
    ordered = nx.Graph()
    ordered.add_nodes_from((node, graph.nodes[node]) for node in sorted(graph, key=lambda node: (node not in stereo_nodes, node)))
    ordered.add_edges_from(graph.edges(data=True))
    ordered.graph.update(atom_stereo=atom_stereo, bond_stereo=bond_stereo)
    return ordered


class _StereoMatcher(nx.algorithms.isomorphism.GraphMatcher):
    def __init__(self, first, second):
        super().__init__(
            first, second,
            node_match=nx.algorithms.isomorphism.categorical_node_match("label", ""),
            edge_match=nx.algorithms.isomorphism.categorical_edge_match("label", ""),
        )
        self.atom_checks = defaultdict(list)
        for (side, center), (neighbors, tag) in first.graph["atom_stereo"].items():
            for node in (center, *neighbors):
                self.atom_checks[node].append((side, center, neighbors, tag))
        self.bond_checks = defaultdict(list)
        for (side, endpoints), (refs, cis) in first.graph["bond_stereo"].items():
            for node in endpoints | set(refs.values()):
                self.bond_checks[node].append((side, endpoints, refs, cis))

    def semantic_feasibility(self, node, counterpart):
        if not super().semantic_feasibility(node, counterpart):
            return False
        if node not in self.atom_checks and node not in self.bond_checks:
            return True
        mapping = {**self.core_1, node: counterpart}
        for side, center, neighbors, tag in self.atom_checks[node]:
            if center not in mapping or not all(neighbor in mapping for neighbor in neighbors):
                continue
            target_neighbors, target_tag = self.G2.graph["atom_stereo"][(side, mapping[center])]
            mapped = tuple(mapping[neighbor] for neighbor in neighbors)
            if set(mapped) != set(target_neighbors) or (tag != target_tag) != bool(odd_permutation(target_neighbors, mapped)):
                return False
        for side, endpoints, refs, cis in self.bond_checks[node]:
            if not endpoints <= mapping.keys() or not all(ref in mapping for ref in refs.values()):
                continue
            target_endpoints = frozenset(mapping[endpoint] for endpoint in endpoints)
            target_refs, target_cis = self.G2.graph["bond_stereo"][(side, target_endpoints)]
            # An alternate choice of reference substituent reverses that
            # end's orientation. Switching both endpoints preserves E/Z.
            parity = sum(mapping[ref] != target_refs[mapping[endpoint]] for endpoint, ref in refs.items()) % 2
            if bool(cis ^ parity) != target_cis:
                return False
        return True


def reaction_isomorphic(first, second):
    """Check exact ITS labels and mapped local tetrahedral/double-bond parity."""
    return _StereoMatcher(first, second).is_isomorphic()


def _path_id(step_id, path):
    identity = {
        key: value for key, value in path.items()
        if key not in {
            "evidence_state", "path_id", "proposal_id", "electron_flow", "stereo_assignment",
            "stereo_constraints", "region", "grouping_hypothesis", "instance",
        }
    }
    return stable_id("path", [step_id, identity])


class Transitions:
    """WL buckets accelerate VF2 without treating hash equality as equivalence."""

    def __init__(self, graph):
        self.graph = graph
        self.buckets = defaultdict(list)
        for step in graph["transitions"].values():
            its, bucket = self._index(step)
            bucket.append((step, its))

    def _index(self, step):
        its = _its(step, self.graph["species"])
        wl_key = nx.weisfeiler_lehman_graph_hash(its, node_attr="label", edge_attr="label")
        bucket = self.buckets[wl_key, step["reversible"]]
        return its, bucket

    def add(self, draft):
        species = self.graph["species"]
        for product in draft["products"].values():
            species.setdefault(product["species_id"], product)
        outputs = {slot: data["species_id"] for slot, data in draft["products"].items()}
        step = {
            "inputs": draft["inputs"], "outputs": outputs, "edits": draft["edits"],
            "atom_map": draft["atom_map"], "rule_id": draft["rule_id"],
            "reversible": draft.get("reversible", False),
        }
        its, bucket = self._index(step)
        for existing, graph in bucket:
            if reaction_isomorphic(its, graph):
                step = existing
                break
        else:
            step["step_id"] = stable_id("step", {
                key: value for key, value in step.items() if key != "rule_id"
            })
            step["paths"] = []
            self.graph["transitions"][step["step_id"]] = step
            bucket.append((step, its))
        path = {"evidence_state": "hypothesis", **draft["path"]}
        if step["atom_map"] != draft["atom_map"] or step["edits"] != draft["edits"]:
            path["instance"] = {
                "inputs": draft["inputs"], "outputs": outputs,
                "atom_map": draft["atom_map"], "edits": draft["edits"],
            }
        path["path_id"] = _path_id(step["step_id"], path)
        if any(item["path_id"] == path["path_id"] for item in step["paths"]):
            return step, False
        step["paths"].append(path)
        step["paths"].sort(key=lambda item: item["path_id"])
        return step, True


def finalize_graph(graph, compute_policy=None):
    from rph_preparation.network import compile_compute_intents

    graph["graph_id"] = graph["topology_id"] = identify_graph(graph)
    graph["compute_intents"] = list(compile_compute_intents(graph, compute_policy))
    return graph
