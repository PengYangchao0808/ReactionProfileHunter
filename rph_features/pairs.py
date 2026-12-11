"""F4 competition descriptors.

F4 compares competing pathways with a **fixed A/B order**:

.. math:: \\Delta X_{AB} = X_A - X_B

``A`` is the main pathway (pathway kind ``main``) and ``B`` a competing pathway
(``competitive`` / ``alternative`` / ``side_reaction`` / ``stereo_branch`` /
``regio_branch``), sorted deterministically by ``pathway_id``.  A/B pairing is
based on **reactant chemical identity** rather than raw ``species_id`` because
Agent P does not de-duplicate species: two pathways competing on the same
reaction may name different species ids whose ``identity_hash`` (falling back to
canonical SMILES) agrees.  A main and a competitor must also have different
explicit products.  The difference is only defined when both sides share the
same reference method, the same fidelity level and the same unit; otherwise the
pair is ``missing`` with ``reference_mismatch``.  Swapping A/B negates every
difference, which the ``F4.swap_ab`` specification flag exercises (and tests
assert).

Pathway-level values aggregate the per-step F3 features by **summation**
(``aggregation=sum_of_step_barriers`` / ``sum_of_step_reaction_energies``) so a
multi-step pathway keeps a comparable electronic energy span.  No experimental
temperature, population or Gibbs quantity is involved.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from rph_features import specs

_MISSING = specs.FeatureValue.missing
_OK = specs.FeatureValue.ok

_PATHWAY_AGGREGATES: Mapping[str, str] = {
    "F4.delta_delta_e_barrier_kcal": "F3.delta_e_barrier_kcal",
    "F4.delta_delta_reaction_energy_kcal": "F3.reaction_energy_kcal",
}


def pair_delta(value_a: float, value_b: float) -> float:
    """Return the signed fixed-order difference ``value_a - value_b``."""

    return float(value_a) - float(value_b)


@dataclass(frozen=True)
class PathwayAggregate:
    """One pathway-level value aggregated from its step features."""

    value: float | None
    reason: str | None
    level: str | None
    method: str | None
    source_asset_ids: tuple[str, ...]
    execution_mode: str = "unknown"

    @property
    def ok(self) -> bool:
        return self.reason is None and self.value is not None


def aggregate_pathway_feature(
    feature_id: str,
    pathway_id: str,
    step_ids: Sequence[str],
    step_features: Mapping[tuple[str, str], Mapping[str, specs.FeatureValue]],
) -> PathwayAggregate:
    """Sum one F3 feature over the ordered steps of a pathway."""

    total = 0.0
    levels: list[str] = []
    methods: list[str] = []
    source_ids: list[str] = []
    modes: list[str] = []
    for step_id in step_ids:
        step_result = step_features.get((pathway_id, step_id)) or {}
        value = step_result.get(feature_id)
        if value is None or value.status != "ok" or value.value is None:
            reason = value.reason if value is not None and value.reason else "not_computed"
            return PathwayAggregate(
                value=None,
                reason=reason,
                level=value.level if value is not None else None,
                method=value.method if value is not None else None,
                source_asset_ids=tuple(value.source_asset_ids) if value is not None else (),
                execution_mode=value.execution_mode if value is not None else "unknown",
            )
        total += float(value.value)
        levels.append(value.level)
        if value.method:
            methods.append(value.method)
        source_ids.extend(value.source_asset_ids)
        modes.append(value.execution_mode)
    if not step_ids:
        return PathwayAggregate(
            value=None,
            reason="not_computed",
            level=None,
            method=None,
            source_asset_ids=(),
            execution_mode="unknown",
        )
    return PathwayAggregate(
        value=total,
        reason=None,
        level=_single_or_none(levels),
        method=_single_or_none(methods),
        source_asset_ids=tuple(sorted(set(source_ids))),
        execution_mode=sources_aggregate_modes(modes),
    )


def sources_aggregate_modes(modes: Sequence[str]) -> str:
    """Aggregate execution modes (design section 8.4) without an import cycle."""

    from rph_features.sources import aggregate_execution_mode

    return aggregate_execution_mode(modes)


def _single_or_none(values: Sequence[str]) -> str | None:
    unique = sorted({str(value) for value in values if str(value or "").strip()})
    if len(unique) == 1:
        return unique[0]
    return None


def _aggregate_reason(feature_id: str, reason: str | None) -> str:
    if reason in (None, "not_computed"):
        return "missing_barrier" if "barrier" in feature_id else "missing_reaction_energy"
    return reason


def compute_pair_features(
    *,
    main_pathway: Mapping[str, Any],
    competitor: Mapping[str, Any] | None,
    pathway_steps: Mapping[str, Sequence[str]],
    step_features: Mapping[tuple[str, str], Mapping[str, specs.FeatureValue]],
    specs_bundle: Mapping[str, Any],
    pathway_context: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute the F4 features of one (A, B) pathway pair.

    Returns a mapping with ``pathway_a``, ``pathway_b`` and the feature values.
    A ``None`` competitor represents the "no competition path" case: every
    feature is ``missing`` with ``no_competition_path``.

    ``pathway_context`` (built by :func:`pathway_comparison_context`) carries the
    pathway molecularity and standard-state declaration used by rule A-5: a
    mono- vs bimolecular barrier comparison is only defined when both pathways
    declare a standard-state convention.  Without context the comparison is not
    performed conservatively? -- no: the historical same-molecularity M0 pairs
    stay computable, and a missing declaration is caught by the extractor, which
    always passes the context.
    """

    f4_specs = _f4_specs(specs_bundle)
    swap = bool(f4_specs.get("swap_ab", False))
    main_id = str(main_pathway.get("pathway_id") or "")
    competitor_id = str(competitor.get("pathway_id") or "") if competitor else ""

    pathway_a, pathway_b = (competitor_id, main_id) if swap else (main_id, competitor_id)
    main_steps = pathway_steps.get(main_id, ())
    competitor_steps = pathway_steps.get(competitor_id, ()) if competitor_id else ()
    context = pathway_context or {}

    if competitor is None:
        features = {
            feature_id: _MISSING("no_competition_path")
            for feature_id in _PATHWAY_AGGREGATES
        }
        return {
            "pathway_a": pathway_a,
            "pathway_b": pathway_b,
            "features": features,
        }

    main_aggregates = {
        feature_id: aggregate_pathway_feature(source_id, main_id, main_steps, step_features)
        for feature_id, source_id in _PATHWAY_AGGREGATES.items()
    }
    competitor_aggregates = {
        feature_id: aggregate_pathway_feature(
            source_id, competitor_id, competitor_steps, step_features
        )
        for feature_id, source_id in _PATHWAY_AGGREGATES.items()
    }
    standard_state_reason = _standard_state_mismatch(main_id, competitor_id, context)

    features: dict[str, specs.FeatureValue] = {}
    for feature_id, source_id in _PATHWAY_AGGREGATES.items():
        main_value = main_aggregates[feature_id]
        competitor_value = competitor_aggregates[feature_id]
        pair_mode = sources_aggregate_modes(
            [main_value.execution_mode, competitor_value.execution_mode]
        )
        if not main_value.ok:
            features[feature_id] = _MISSING(
                _aggregate_reason(feature_id, main_value.reason),
                level=main_value.level or specs.DEFAULT_LEVEL,
                source_asset_ids=main_value.source_asset_ids,
                execution_mode=pair_mode,
            )
            continue
        if not competitor_value.ok:
            features[feature_id] = _MISSING(
                _aggregate_reason(feature_id, competitor_value.reason),
                level=competitor_value.level or specs.DEFAULT_LEVEL,
                source_asset_ids=competitor_value.source_asset_ids,
                execution_mode=pair_mode,
            )
            continue
        if standard_state_reason:
            features[feature_id] = _MISSING(
                standard_state_reason,
                level=main_value.level or specs.DEFAULT_LEVEL,
                source_asset_ids=tuple(
                    sorted(
                        set(main_value.source_asset_ids)
                        | set(competitor_value.source_asset_ids)
                    )
                ),
                execution_mode=pair_mode,
            )
            continue
        if bool(f4_specs.get("require_same_reference", True)):
            mismatch = _reference_mismatch(main_value, competitor_value)
            if mismatch:
                features[feature_id] = _MISSING(
                    mismatch,
                    level=main_value.level or specs.DEFAULT_LEVEL,
                    source_asset_ids=tuple(
                        sorted(set(main_value.source_asset_ids) | set(competitor_value.source_asset_ids))
                    ),
                    execution_mode=pair_mode,
                )
                continue
        value_a = competitor_value.value if swap else main_value.value
        value_b = main_value.value if swap else competitor_value.value
        features[feature_id] = _OK(
            pair_delta(value_a, value_b),  # type: ignore[arg-type]
            level=main_value.level or competitor_value.level or specs.DEFAULT_LEVEL,
            method=main_value.method or competitor_value.method,
            source_asset_ids=tuple(
                sorted(set(main_value.source_asset_ids) | set(competitor_value.source_asset_ids))
            ),
            execution_mode=pair_mode,
        )
    return {"pathway_a": pathway_a, "pathway_b": pathway_b, "features": features}


def _standard_state_mismatch(
    main_id: str,
    competitor_id: str,
    context: Mapping[str, Mapping[str, Any]],
) -> str | None:
    """Rule A-5: mono- vs bimolecular barriers need a declared standard state."""

    main = context.get(main_id) or {}
    competitor = context.get(competitor_id) or {}
    main_molecularity = main.get("molecularity")
    competitor_molecularity = competitor.get("molecularity")
    if main_molecularity is None or competitor_molecularity is None:
        return None
    if int(main_molecularity) == int(competitor_molecularity):
        return None
    if bool(main.get("standard_state_declared")) and bool(
        competitor.get("standard_state_declared")
    ):
        return None
    return "standard_state_undeclared"


def pathway_comparison_context(
    graph: Mapping[str, Any],
    pathway_steps: Mapping[str, Sequence[str]],
) -> dict[str, dict[str, Any]]:
    """Build the rule-A5 comparison context for every pathway of ``graph``.

    ``molecularity`` is the number of net reactant molecules of a pathway (the
    sum of declared step stoichiometry when the graph carries it, otherwise the
    number of declared reactants).  ``standard_state_declared`` is True only when
    every step of the pathway declares a ``standard_state`` block (decision
    D-022); the common declaration is kept for provenance.
    """

    steps = {
        str(step.get("step_id") or ""): step
        for step in graph.get("steps") or ()
        if isinstance(step, Mapping)
    }
    pathways = [
        pathway for pathway in graph.get("pathways") or () if isinstance(pathway, Mapping)
    ]
    context: dict[str, dict[str, Any]] = {}
    for pathway in pathways:
        pathway_id = str(pathway.get("pathway_id") or "")
        step_ids = [str(step_id) for step_id in pathway_steps.get(pathway_id, pathway.get("step_ids") or ())]
        net_ids: list[str] = []
        produced: set[str] = set()
        standard_states: list[Mapping[str, Any]] = []
        all_declared = bool(step_ids)
        for step_id in step_ids:
            step = steps.get(step_id) or {}
            for reactant in step.get("reactants") or ():
                if str(reactant) not in produced and str(reactant) not in net_ids:
                    net_ids.append(str(reactant))
            for product in step.get("products") or ():
                produced.add(str(product))
            declared = step.get("standard_state")
            if isinstance(declared, Mapping):
                standard_states.append(declared)
            else:
                all_declared = False
        context[pathway_id] = {
            "molecularity": len(net_ids),
            "net_reactant_ids": net_ids,
            "standard_state_declared": all_declared,
            "standard_states": [dict(state) for state in standard_states],
        }
    return context


def _reference_mismatch(a: PathwayAggregate, b: PathwayAggregate) -> str | None:
    if a.level and b.level and a.level != b.level:
        return "reference_mismatch"
    if a.method and b.method and a.method != b.method:
        return "reference_mismatch"
    return None


def _f4_specs(specs_bundle: Mapping[str, Any]) -> Mapping[str, Any]:
    from rph_features.sources import as_mapping

    return as_mapping(specs_bundle.get("F4"))


#: Species fields used to establish chemical identity, most authoritative first.
_IDENTITY_FIELDS = (
    "identity_hash",
    "inchikey",
    "inchi_key",
    "canonical_smiles",
    "mapped_smiles",
    "smiles",
)


def _identity_text(species: Mapping[str, Any], field: str) -> str:
    value = species.get(field)
    if value in (None, ""):
        return ""
    return str(value).strip()


def species_identities_compatible(
    first: Mapping[str, Any] | None,
    second: Mapping[str, Any] | None,
) -> bool:
    """Return whether two graph species denote the same molecule.

    P does not de-duplicate species, so the same chemical entity may appear
    under different ``species_id`` values.  Identity is therefore compared on
    the *most authoritative field present on both sides*: ``identity_hash``
    first, then InChIKey, then canonical SMILES (then mapped/plain SMILES).
    When both sides carry an identity hash, a hash mismatch is final -- two
    stereoisomers with the same canonical SMILES are still different species.
    """

    if first is None or second is None:
        return False
    for field in _IDENTITY_FIELDS:
        left = _identity_text(first, field)
        right = _identity_text(second, field)
        if left and right:
            return left == right
    return str(first.get("species_id") or "") == str(second.get("species_id") or "")


def _species_lookup(graph: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {
        str(species.get("species_id") or ""): species
        for species in graph.get("species") or ()
        if isinstance(species, Mapping)
    }


def _step_lookup(graph: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {
        str(step.get("step_id") or ""): step
        for step in graph.get("steps") or ()
        if isinstance(step, Mapping)
    }


def _net_reactant_species_ids(
    graph: Mapping[str, Any],
    pathway: Mapping[str, Any],
) -> list[str]:
    """Return the *net input* reactant species ids of a pathway, in order.

    Intermediate species produced by an earlier step of the same pathway are
    not net inputs, so a two-step ``A + B -> I -> P`` pathway competes on
    ``{A, B}`` just like a one-step ``A + B -> P2`` competitor.
    """

    steps = _step_lookup(graph)
    produced: set[str] = set()
    net: list[str] = []
    for step_id in pathway.get("step_ids") or ():
        step = steps.get(str(step_id))
        if step is None:
            continue
        for reactant in step.get("reactants") or ():
            reactant_id = str(reactant)
            if reactant_id in produced or reactant_id in net:
                continue
            net.append(reactant_id)
        for product in step.get("products") or ():
            produced.add(str(product))
    return net


def _reactant_identity_sets(
    graph: Mapping[str, Any],
    pathway: Mapping[str, Any],
) -> tuple[tuple[str, ...], dict[str, Mapping[str, Any]]]:
    species_lookup = _species_lookup(graph)
    return tuple(_net_reactant_species_ids(graph, pathway)), species_lookup


def _sets_compatible(
    left_ids: Sequence[str],
    right_ids: Sequence[str],
    species_lookup: Mapping[str, Mapping[str, Any]],
) -> bool:
    """Match two reactant id sets molecule-by-molecule (P duplicates ids)."""

    if len(left_ids) != len(right_ids):
        return False
    used: set[int] = set()

    def match(position: int) -> bool:
        if position == len(left_ids):
            return True
        left = species_lookup.get(left_ids[position])
        for index, right_id in enumerate(right_ids):
            if index in used:
                continue
            right = species_lookup.get(right_id)
            if species_identities_compatible(left, right):
                used.add(index)
                if match(position + 1):
                    return True
                used.remove(index)
        return False

    return match(0)


def _same_product(
    main: Mapping[str, Any],
    competitor: Mapping[str, Any],
    species_lookup: Mapping[str, Mapping[str, Any]],
) -> bool:
    main_product = species_lookup.get(str(main.get("product_species_id") or ""))
    competitor_product = species_lookup.get(str(competitor.get("product_species_id") or ""))
    if main_product is None or competitor_product is None:
        return False
    return species_identities_compatible(main_product, competitor_product)


def _same_experiment(main: Mapping[str, Any], competitor: Mapping[str, Any]) -> bool:
    """Optional confirmation: declared experiment/substrate must not disagree."""

    for field in ("experiment_id", "substrate_id"):
        left = str(main.get(field) or "").strip()
        right = str(competitor.get(field) or "").strip()
        if left and right and left != right:
            return False
    return True


def _competition_compatible(
    graph: Mapping[str, Any],
    main: Mapping[str, Any],
    competitor: Mapping[str, Any],
) -> bool:
    """Whether ``competitor`` is a genuine A/B competition partner of ``main``.

    Requirements per the M0 decision:

    * identical *chemical* net-reactant identity set (``identity_hash`` first,
      canonical SMILES as fallback) -- P does not de-duplicate species,
    * a different explicit product,
    * no contradicting experiment/substrate declaration.
    """

    main_ids, species_lookup = _reactant_identity_sets(graph, main)
    competitor_ids, _ = _reactant_identity_sets(graph, competitor)
    if not main_ids or not competitor_ids:
        return False
    if not _sets_compatible(main_ids, competitor_ids, species_lookup):
        return False
    if _same_product(main, competitor, species_lookup):
        return False
    return _same_experiment(main, competitor)


def competition_pairs(
    graph: Mapping[str, Any],
    specs_bundle: Mapping[str, Any],
) -> list[tuple[Mapping[str, Any], Mapping[str, Any] | None]]:
    """Return deterministic ``(main, competitor|None)`` pathway pairs.

    A/B pairing is based on **reactant chemical identity**, not on raw
    ``species_id``: P keeps duplicated species for the same molecule, so two
    competing pathways may reference different ids whose ``identity_hash`` /
    ``canonical_smiles`` agree.  Main and competitor must also have a different
    explicit product.  A main pathway without any matching competitor is still
    emitted (with ``competitor=None``) so downstream code sees an explicit
    ``missing`` row with reason ``no_competition_path`` instead of silently
    losing coverage.
    """

    f4_specs = _f4_specs(specs_bundle)
    main_kind = str(f4_specs.get("main_kind") or "main")
    competitor_kinds = {
        str(kind) for kind in f4_specs.get("competition_kinds", ())
    }
    pathways = [item for item in graph.get("pathways") or () if isinstance(item, Mapping)]
    mains = [
        pathway
        for pathway in pathways
        if str(pathway.get("kind") or "") == main_kind
    ]
    competitors = [
        pathway
        for pathway in pathways
        if str(pathway.get("kind") or "") in competitor_kinds
    ]
    mains.sort(key=lambda item: str(item.get("pathway_id") or ""))
    competitors.sort(key=lambda item: str(item.get("pathway_id") or ""))

    pairs: list[tuple[Mapping[str, Any], Mapping[str, Any] | None]] = []
    for main in mains:
        matched = [
            competitor
            for competitor in competitors
            if str(competitor.get("pathway_id") or "") != str(main.get("pathway_id") or "")
            and _competition_compatible(graph, main, competitor)
        ]
        if not matched:
            pairs.append((main, None))
            continue
        for competitor in matched:
            pairs.append((main, competitor))
    return pairs


__all__ = [
    "PathwayAggregate",
    "aggregate_pathway_feature",
    "competition_pairs",
    "compute_pair_features",
    "pair_delta",
    "pathway_comparison_context",
    "sources_aggregate_modes",
    "species_identities_compatible",
]
