---
name: rph-electron-flow
description: Propose and deterministically replay electron-flow mechanisms on an existing Preparation V2 ReactionGraph. Use for unresolved activation, rearrangement, side paths, catalyst deactivation, or explicitly observation-guided hypotheses in EXPLAIN.
---

# RPH ElectronFlow

1. Verify the starting graph with `rph-p verify --graph <graph> --json`. Inspect its coverage and reachable markings with `rph-p inspect`. Use `rph-p sites` for registered roles and canonical explicit-atom indices.
2. Choose a reachable marking and bind each participating molecule to its own slot. Use separate slots for two copies of the same species. Retain deterministically enumerated competition paths.
3. Prepare a revision-bound Proposal using the repository's `contracts/schemas/rph.electron_flow_proposal.v1.schema.json`. Group simultaneous arrows into one chemical step. Mark hypotheses informed by products, yields or residuals as `observation_guided` and use a graph published in EXPLAIN.
4. For a configured external provider, keep its environment, revision, checkpoint and sampling budget explicit. `rph_preparation.provider_results.mapped_provider_input` exports mapped inputs. Translate one Bookkeeper step with `normalize_bookkeeper_step` or a compatible FlowER 2.0.0 matrix pair with `normalize_flower_matrix`. Preserve the verified map if preprocessing changes numbering. Report unavailable providers as `MODEL_UNAVAILABLE`. A net matrix difference carries no arrow assignment.
5. Preview with `rph-p apply --graph <graph> --proposal <proposal> --json` or `preview_electron_flow`. Use structured rejection codes to refine the proposal within the caller's proposal budget. Each later step may bind a previous product slot with `$p0` or another emitted slot name.
6. Use `preparation.expand` through the existing RPH Service writer to publish an accepted candidate. Supply the project, paper, reaction, mode, current `base_artifact_id` and proposal under the current aggregate revision. Inspect `new_intent_ids` for incremental work. Treat every accepted mechanism as a candidate until corresponding C evidence is available.
