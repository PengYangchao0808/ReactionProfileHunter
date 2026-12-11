/* GENERATED - do not edit.
 *
 * TypeScript declarations of the contracts source (RPH/contracts/schemas/*.schema.json).
 * Generator: packages/acp-contracts/tools/generate_ts.mjs (acp-contracts 0.1.0, dependency-free, deterministic).
 * Regenerate: node packages/acp-contracts/tools/generate_ts.mjs
 * Zero-diff gate: packages/acp-contracts/tests/test_acp_contracts_generated.py regenerates this file
 * and compares bytes.  Never edit it by hand; edit the schemas.
 *
 * STRUCTURAL TYPES ONLY.  Constraints (@pattern, @minLength, ...), the closed-ness of an object
 * (@additionalProperties forbid) and cross-field rules (@rule) are documentation: TypeScript cannot
 * express them and never validates.  Validate with acp_contracts.models (Python) or a JSON Schema
 * validator before trusting a value.  TypeScript never normalises scientific data.
 *
 * Source SHA-256 at generation time (LF-normalised text of each source file):
 *   cli_envelope.v1.schema.json                    33c30b073f68118c54a31293cd5ba0919d696f8b7df5e63261b517acda12460e
 *   computation_asset.v1.schema.json               9254b0d34af6c2b0e1d9c048fa8fc1057524308459e431ec636e61f3f329b402
 *   compute_spec.v1.schema.json                    8877469a647330fc4c867a4a70691486dbd5519b8a85cff4bf0a625b249d4f3b
 *   legacy_status_crosswalk.v1.schema.json         ebebeb49a95b2afabdfa40d7f7ba3c2f4d21f2327df04dfce811034e90cc062c
 *   path_bundle.v1.schema.json                     a2c13213ecf4eba621cc02f088c8aaab12513148893e9f246f61a90dd2426ec6
 *   rph.electron_flow_proposal.v1.schema.json      631b15f23fbf2e94154822a5188cc75a13ade52d71cc599ff7d33e4e663bdc63
 *   rph.reaction_graph.v2.schema.json              5945ab2cbb241b67749fa20a5dd79e386d6789b39fef5ab82db70277c9f690aa
 *   seed_proposal.v1.schema.json                   c306c13e9822df5516abf19cf6c1bf21ba00b3789f66b0dbcd7e5ee5754fb548
 *   states.v1.schema.json                          66b87d8158089c986e421404193eee51991e17c8ee21c6d4116d614a5c40939c
 *   status_crosswalk.v1.schema.json                b5f7f2ebb9030fbb79566d1c6d94fa958b968cd6882cbeab075c0765e3424468
 *   validation_result.v1.schema.json               733f4eeddb513e1fa5ac034fd144cb451fdd70202a2670bbcd82343733f0eedc
 */

// -- enum and scalar definitions (shared verbatim between schemas) ------------------

/** @pattern ^(?:sha256:)?[0-9a-f]{64}$ */
export type Digest = string;

/**
 * @minLength 1
 * @notPattern ^/
 * @notPattern \\
 * @notPattern ^[A-Za-z]:
 * @notPattern (^|/)\.{1,2}(/|$)
 */
export type RelativePath = string;

export type AssetExecutionMode = "real" | "dry_run" | "skeleton";

export type AssetStatus = "pending" | "running" | "done" | "failed" | "missing" | "superseded" | "skipped";

export type Level = "L4" | "L3" | "L2" | "L1";

export type JobType = "conformer_search" | "geometry_opt" | "ts_opt" | "frequency" | "single_point" | "irc" | "peb_scan" | "path_scan";

export type SpeciesRole = "precursor" | "active_species" | "dipolarophile" | "complex" | "intermediate" | "ts" | "product" | "byproduct" | "spectator";

export type FileRole = "input" | "deck" | "optimized" | "log" | "output" | "endpoint" | "ensemble" | "ensemble_energies" | "evidence" | "manifest" | "diagnostics";

export type EnergyKind = "electronic_energy" | "relative_energy" | "barrier" | "reference_energy";

export type EnsembleScope = "single_conformer" | "conformer_ensemble" | "not_applicable";

/** @pattern ^[0-9a-f]{64}$ */
export type Sha256Hex = string;

/** @pattern ^[A-Za-z0-9_][A-Za-z0-9_.+-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.+-]*)*/?$ */
export type SafeRelativePath = string;

/** @minItems 1 */
export type AxisValues = string[];

/** @pattern ^[a-z0-9_]+(\.[a-z0-9_]+)*$ */
export type SourceSystemId = string;

/** @pattern ^[A-Za-z0-9_]+(\.[A-Za-z0-9_*]+)+$ */
export type RuleId = string;

export type LifecycleStage = "draft" | "in_review" | "decided";

export type ReviewVerdict = "unreviewed" | "flagged" | "verified" | "rejected";

export type ExecutionState = "pending" | "running" | "completed" | "failed" | "cancelled" | "skipped" | "unknown";

export type ValidationState = "not_run" | "incomplete" | "passed" | "failed";

export type ExecutionMode = "real" | "dry_run" | "skeleton" | "unknown";

export type PathBundleStatus = "unchecked" | "usable" | "unusable" | "needs_review";

/**
 * @minItems 2
 * @maxItems 2
 */
export type PrepAtomRef = (string | number)[];

export type SeedProposalStatus = "accepted" | "rejected" | "needs_review";

export type SelectionSource = "ranking" | "human" | "validation";

export type ValidationStatus = "not_run" | "incomplete" | "passed" | "failed";

// -- models: `field?: T` = optional and non-nullable, `field: T | null` = required and nullable ---

/**
 * Schemas: computation_asset.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface IrcEndpoints {
    forward?: string | null;
    reverse?: string | null;
}

/**
 * Evidence of an asset.
 *
 * Schemas: computation_asset.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface AssetEvidence {
    /** @minimum 0 */
    natoms?: number;
    /** @minimum 0 */
    atom_count?: number;
    charges?: number[];
    charge_model?: string;
    bond_orders?: Record<string, number>;
    reaction_center_atoms?: number[];
    reaction_center_bonds?: number[][];
    reaction_center_bonds_index_space?: string;
    frequencies_cm1?: number[];
    imaginary_frequencies_cm1?: number[];
    /** @minimum 0 */
    n_imag?: number;
    ts_mode_valid?: boolean;
    irc_endpoints?: IrcEndpoints;
    endpoint_ok?: boolean;
    identity_ok?: boolean;
    directions?: string;
    optimization_converged?: boolean;
    converged?: boolean;
    gradient_norm_hartree_per_bohr?: number;
    forming_distances_angstrom?: number[];
    center_angle_degree?: number;
    /** @minimum 0 */
    n_conformers?: number;
    /** @minimum 0 */
    n_retained?: number;
    relative_energies_kcal?: number[];
    retention_rule?: string;
    energy_window_kcal?: number;
    deduplicate?: boolean;
    homo_hartree?: number;
    lumo_hartree?: number;
    homo_lumo_gap_hartree?: number;
    wall_time_s?: number | null;
    energy_source?: string;
    engine_status?: string;
    synthetic?: boolean;
    skipped?: boolean;
    reason?: string;
    error?: string;
    integrity_errors?: string[];
    superseded_by?: string;
    superseded_reason?: string;
    refinement_manifest?: string;
}

/**
 * One declared file of an asset.
 *
 * Schemas: computation_asset.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface AssetFileEntry {
    /** @minLength 1 */
    kind: string;
    /**
     * @minLength 1
     * @notPattern ^/
     * @notPattern \\
     * @notPattern ^[A-Za-z]:
     * @notPattern (^|/)\.{1,2}(/|$)
     */
    path: RelativePath;
    /** @pattern ^(?:sha256:)?[0-9a-f]{64}$ */
    sha256?: Digest;
    /** @pattern \S */
    artifact_ref?: string;
    /** @minimum 0 */
    size_bytes?: number;
    /** @minLength 1 */
    mime_type?: string;
    role?: FileRole;
}

/**
 * The legal values of the five canonical axes.
 *
 * Schemas: legacy_status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface CanonicalAxes {
    /** @minItems 1 */
    lifecycle_stage: AxisValues;
    /** @minItems 1 */
    review_verdict: AxisValues;
    /** @minItems 1 */
    execution_state: AxisValues;
    /** @minItems 1 */
    validation_state: AxisValues;
    /** @minItems 1 */
    execution_mode: AxisValues;
}

/**
 * The single JSON object a command prints on stdout with `--json`, for success and failure alike (runbook T06 section 9.2: one line on stdout, logs on stderr).
 *
 * Schemas: cli_envelope.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 * @rule ok_true_means_exit_zero_and_no_error: A successful command exits 0 and carries no error object.
 * @rule not_ok_means_nonzero_exit_and_error: A failed command exits 1..5 and carries an error object.
 * @rule exit_4_is_retryable: Exit code 4 (transient external failure) is the only retryable outcome.
 * @rule other_exit_codes_are_not_retryable: Every other exit code is not retryable (0 has no error object at all).
 */
export interface CliEnvelope {
    schema_version: "rph.compute.envelope.v1";
    command: string | null;
    ok: boolean;
    exit_code: 0 | 1 | 2 | 3 | 4 | 5;
    /** @pattern \S */
    request_id: string | null;
    error: CliEnvelopeError | null;
    data: unknown;
}

/**
 * Null on success.
 *
 * Schemas: cli_envelope.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface CliEnvelopeError {
    /** @pattern ^[a-z][a-z0-9_]*$ */
    code: string;
    /** @minLength 1 */
    message: string;
    retryable: boolean;
    details: Record<string, unknown>;
}

/**
 * Explicit electronic state of a real asset (rule A4: never defaulted).
 *
 * Schemas: computation_asset.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface ElectronicState {
    charge: number;
    /** @minimum 1 */
    multiplicity: number;
}

/**
 * What the QC engine itself reported about completion (execution semantics, not a scientific verdict).
 *
 * Schemas: computation_asset.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface EngineReported {
    terminated_normally: boolean;
    optimization_converged: boolean | null;
    /** @minimum 0 */
    n_imaginary: number;
}

/**
 * One computation asset entry of `qc_asset.v1.json`.
 *
 * Schemas: computation_asset.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 * @rule real_is_not_synthetic: if-condition must hold
 * @rule dry_run_and_skeleton_are_synthetic: if-condition must hold
 * @rule written_assets_declare_file_digests: An asset with an explicit execution_mode declares a SHA-256 for every file.
 * @rule real_assets_carry_rule_a2_fields: if-condition must hold
 * @rule real_assets_declare_complete_file_records: if-condition must hold
 * @rule done_real_assets_are_digest_bound: A done real asset binds its input, output and fingerprint digests and carries an energy record.
 * @rule files entries unique by artifact_ref
 */
export interface ComputationAsset {
    /** @pattern \S */
    asset_id: string;
    job_key?: string;
    obligation_id?: string | null;
    run_id?: string | null;
    species_id?: string | null;
    step_id?: string | null;
    pathway_id?: string | null;
    conformer_id?: string | null;
    profile_id?: string | null;
    level: Level;
    job_type: JobType;
    job_spec?: string | null;
    job_spec_options?: Record<string, unknown>;
    role: SpeciesRole;
    status: AssetStatus;
    /** @minimum 1 */
    attempt?: number;
    execution_mode?: AssetExecutionMode;
    synthetic?: boolean;
    geometry_sha256: string;
    geometry_ref?: string | null;
    atom_order_ref?: string;
    input_digest?: string | null;
    output_digest?: string | null;
    input_fingerprint?: string | null;
    /** @minLength 1 */
    observed_engine_version?: string | null;
    engine: string;
    engine_version?: string | null;
    electronic_state?: ElectronicState;
    engine_reported?: EngineReported;
    units: Record<string, unknown>;
    files: AssetFileEntry[];
    energy?: Record<string, unknown> | null;
    evidence: AssetEvidence;
    error?: string | null;
    created_utc?: string;
    optional?: boolean;
    method_label?: string | null;
    conformer_scope?: string | null;
    charge?: number | null;
    multiplicity?: number | null;
    superseded_by?: string;
}

/**
 * Read model of `qc_asset.v1.json`, the RPH-C computation asset file (rph_core/v5/contracts.py validate_qc_asset, rph_core/v5/planning/assets.py build_asset / build_asset_file, execu...
 *
 * Schemas: computation_asset.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 * @rule assets entries unique by asset_id
 */
export interface ComputationAssetFile {
    schema_version: "qc_asset.v1";
    run_id: string | null;
    profile_id: string;
    graph_id?: string | null;
    level?: "L4" | "L3" | "L2" | "L1" | null;
    units?: Record<string, unknown>;
    created_utc?: string;
    assets: ComputationAsset[];
}

/**
 * Orthogonal state axes.
 *
 * Schemas: states.v1, status_crosswalk.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 * @rule non_real_evidence_is_never_validated: Evidence whose execution_mode is dry_run or skeleton can never carry validation_state `passed`: a dry run or a skeleton check is never scientifically validated as real (runbook T04-A; RPH decision D-015/D-016). `synthetic` in RPH is the derived boolean `execution_mode != real` (rph_core/v5/planning/assets.py build_asset), so it is covered by the same rule. `unknown` is not forbidden here: the axes are orthogonal and a validator may record a passed validation of evidence whose production mode the record does not carry; that `passed` is then the validator's statement, never inferred from the execution.
 */
export interface ComputationEvidenceState {
    execution_state: ExecutionState;
    validation_state: ValidationState;
    execution_mode: ExecutionMode;
}

/**
 * How and by whom the capability is executed.
 *
 * Schemas: compute_spec.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface ExecutionPolicy {
    /** @pattern \S */
    provider: string;
    /** @pattern \S */
    implementation_version: string;
    /** @pattern ^[0-9a-f]{64}$ */
    protocol_sha256: Sha256Hex;
    execution_mode: "dry_run" | "offline-replay" | "real";
}

/**
 * One content-addressed input file.
 *
 * Schemas: compute_spec.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface InputArtifact {
    /** @pattern \S */
    artifact_id: string;
    /** @pattern ^[A-Za-z0-9_][A-Za-z0-9_.+-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.+-]*)*/?$ */
    relative_path: SafeRelativePath;
    /** @pattern ^[0-9a-f]{64}$ */
    sha256: Sha256Hex;
}

/**
 * Where the provider writes results, relative to the request root.
 *
 * Schemas: compute_spec.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface OutputLocation {
    /** @pattern ^[A-Za-z0-9_][A-Za-z0-9_.+-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.+-]*)*/?$ */
    relative_path: SafeRelativePath;
}

/**
 * ComputePort request (ComputeSpec v0), the shape fixed by COMPUTE_PORT_MAPPING.md section 5.
 *
 * Schemas: compute_spec.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface ComputeSpec {
    schema_version: "1.0";
    /** @pattern \S */
    request_id: string;
    /** @pattern ^[a-z0-9][a-z0-9._-]*$ */
    capability_id: string;
    execution_policy: ExecutionPolicy;
    inputs: InputArtifact[];
    required_evidence: string[];
    output: OutputLocation;
}

/**
 * A rule applies only when the record field at the dotted path equals this value.
 *
 * Schemas: legacy_status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface Condition {
    /** @pattern \S */
    field: string;
    equals: string | number | boolean | null;
}

/**
 * A record field that contradicts the legacy mode downgrades the evidence mode (fail-closed).
 *
 * Schemas: legacy_status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface ContradictionRule {
    /** @pattern ^[A-Za-z0-9_]+(\.[A-Za-z0-9_*]+)+$ */
    id: RuleId;
    /** @pattern ^[a-z0-9_]+(\.[a-z0-9_]+)*$ */
    source_system: SourceSystemId;
    /** @pattern \S */
    field: string;
    equals: string | number | boolean | null;
    /** @minLength 1 */
    legacy_mode: string;
    execution_mode: ExecutionMode;
    note: string;
}

/**
 * Schemas: rph.electron_flow_proposal.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepElectronEndpoint {
    kind: "atom" | "bond";
    /**
     * @minItems 1
     * @maxItems 2
     */
    atoms: PrepAtomRef[];
}

/**
 * Schemas: rph.electron_flow_proposal.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepElectronMove {
    source: PrepElectronEndpoint;
    target: PrepElectronEndpoint;
    electrons: 1 | 2;
}

/**
 * Schemas: rph.electron_flow_proposal.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepBondEdit {
    /**
     * @minItems 2
     * @maxItems 2
     */
    atoms: PrepAtomRef[];
    order: 0 | 1 | 1.5 | 2 | 3 | 4;
}

/**
 * Schemas: rph.electron_flow_proposal.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepChargeEdit {
    /**
     * @minItems 2
     * @maxItems 2
     */
    atom: PrepAtomRef;
    charge: number;
}

/**
 * Schemas: rph.electron_flow_proposal.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepRadicalEdit {
    /**
     * @minItems 2
     * @maxItems 2
     */
    atom: PrepAtomRef;
    /** @minimum 0 */
    electrons: number;
}

/**
 * Schemas: rph.electron_flow_proposal.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepStereoEdit {
    /**
     * @minItems 2
     * @maxItems 2
     */
    atom: PrepAtomRef;
    /** @minLength 1 */
    tag: string;
}

/**
 * Schemas: rph.electron_flow_proposal.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepNetEdits {
    bonds?: PrepBondEdit[];
    charges?: PrepChargeEdit[];
    radicals?: PrepRadicalEdit[];
    stereo?: PrepStereoEdit[];
}

/**
 * Schemas: rph.electron_flow_proposal.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepElectronStep {
    participant_slots: Record<string, string>;
    net_edits?: PrepNetEdits;
    /** @minItems 1 */
    moves?: PrepElectronMove[];
    reversible?: boolean;
    /** @minLength 1 */
    mechanism?: string;
    /** @minLength 1 */
    region?: string;
    /** @minLength 1 */
    grouping_hypothesis?: string;
}

/**
 * A revision-bound, unverified sequence of electron moves or proposed net changes.
 *
 * Schemas: rph.electron_flow_proposal.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface ElectronFlowProposalV1 {
    schema_version: "rph.electron_flow_proposal.v1";
    /** @minLength 1 */
    starting_graph: string;
    source: "rule" | "llm" | "flower" | "bookkeeper";
    representation: "native_moves" | "derived_moves" | "net_edits_only";
    /** @minItems 1 */
    steps: PrepElectronStep[];
    marking?: Record<string, number>;
    observation_guided?: boolean;
    /** @minLength 1 */
    model_revision?: string;
    /** @minLength 1 */
    checkpoint_id?: string;
    seed?: number;
    /** @minimum 1 */
    sampling_budget?: number;
    model_score?: number;
    evidence_refs?: string[];
    /** @minLength 1 */
    reason?: string;
}

/**
 * Energy record of an asset.
 *
 * Schemas: computation_asset.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface Energy {
    value?: number | null;
    unit?: string;
    kind?: EnergyKind;
    model_profile_ref?: string;
    reference?: string;
    ensemble_scope?: EnsembleScope;
    method?: string;
    basis?: string | null;
    hartree?: number | null;
}

/**
 * One energy channel of a frame.
 *
 * Schemas: path_bundle.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface EnergyChannel {
    value: number;
    unit: "hartree";
    method_id: string | null;
}

/**
 * Dotted path of each review evidence slot inside the adapter record; null when the source carries no such field.
 *
 * Schemas: legacy_status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface EvidenceFields {
    reviewer: string | null;
    reviewed_at: string | null;
    content_sha256: string | null;
    event_id: string | null;
}

/**
 * A legacy literal that looks like a review or validation verdict and must never be mapped to one.
 *
 * Schemas: legacy_status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface ExcludedLookalike {
    /** @minLength 1 */
    source_system: string;
    /** @minLength 1 */
    literal: string;
    not_a: "review_verdict" | "validation_state";
    /** @minLength 1 */
    reason: string;
}

/**
 * Explicit legacy execution-mode literals and the evidence mode each maps to; every other value maps to `otherwise`.
 *
 * Schemas: legacy_status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface ExecutionModeRule {
    /** @pattern ^[A-Za-z0-9_]+(\.[A-Za-z0-9_*]+)+$ */
    id: RuleId;
    /** @pattern ^[a-z0-9_]+(\.[a-z0-9_]+)*$ */
    source_system: SourceSystemId;
    /** @pattern \S */
    field: string;
    legacy_values: Record<string, ExecutionMode>;
    otherwise: ExecutionMode;
    note?: string;
}

/**
 * Schemas: legacy_status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface ExecutionStateRule {
    /** @pattern ^[A-Za-z0-9_]+(\.[A-Za-z0-9_*]+)+$ */
    id: RuleId;
    /** @pattern ^[a-z0-9_]+(\.[a-z0-9_]+)*$ */
    source_system: SourceSystemId;
    /** @minLength 1 */
    legacy_status: string;
    when?: Condition;
    execution_state: ExecutionState;
    note?: string;
}

/**
 * Where the record came from and which crosswalk rules produced the result.
 *
 * Schemas: status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface LegacyProvenance {
    /** @pattern ^[a-z0-9_]+(\.[a-z0-9_]+)*$ */
    source_system: string;
    legacy_status: string | null;
    rule_ids: string[];
    missing_evidence: ("reviewer" | "reviewed_at" | "content_sha256" | "event_id")[];
    notes: string[];
}

/**
 * The canonical (lifecycle_stage, review_verdict) pair a rule maps to.
 *
 * Schemas: legacy_status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface Verdict {
    lifecycle_stage: LifecycleStage;
    review_verdict: ReviewVerdict;
}

/**
 * How one legacy review status maps, with and without complete evidence.
 *
 * Schemas: legacy_status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface ReviewRule {
    /** @pattern ^[A-Za-z0-9_]+(\.[A-Za-z0-9_*]+)+$ */
    id: RuleId;
    /** @pattern ^[a-z0-9_]+(\.[a-z0-9_]+)*$ */
    source_system: SourceSystemId;
    /** @minLength 1 */
    legacy_status: string;
    decision_kind: "none" | "final" | "non_final";
    with_complete_evidence: Verdict | null;
    without_complete_evidence: Verdict;
    note: string;
}

/**
 * One legacy source system and where its status and evidence live.
 *
 * Schemas: legacy_status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface Source {
    /** @pattern ^[a-z0-9_]+(\.[a-z0-9_]+)*$ */
    source_system: SourceSystemId;
    kind: "review" | "computation";
    /** @minLength 1 */
    description: string;
    status_field?: string | null;
    known_statuses: string[];
    human_guard?: Condition;
    evidence_fields?: EvidenceFields;
    evidence_notes?: Record<string, string>;
    source_refs: string[];
    source_verified: "read" | "cited_only";
}

/**
 * Schemas: legacy_status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface ValidationStateRule {
    /** @pattern ^[A-Za-z0-9_]+(\.[A-Za-z0-9_*]+)+$ */
    id: RuleId;
    /** @pattern ^[a-z0-9_]+(\.[a-z0-9_]+)*$ */
    source_system: SourceSystemId;
    /** @minLength 1 */
    legacy_status: string;
    when?: Condition;
    validation_state: ValidationState;
    note?: string;
}

/**
 * Shape of the crosswalk data document contracts/crosswalk/legacy-status-crosswalk.v1.json.
 *
 * Schemas: legacy_status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 * @rule sources entries unique by source_system
 */
export interface LegacyStatusCrosswalk {
    schema_version: "legacy-status-crosswalk.v1";
    /** @minLength 1 */
    description: string;
    canonical_axes: CanonicalAxes;
    /** @minItems 4 */
    evidence_slots: string[];
    /** @minItems 1 */
    rules: string[];
    /** @minItems 2 */
    non_interchangeable: string[];
    sources: Source[];
    review_rules: ReviewRule[];
    execution_state_rules: ExecutionStateRule[];
    validation_state_rules: ValidationStateRule[];
    execution_mode_rules: ExecutionModeRule[];
    execution_mode_contradictions: ContradictionRule[];
    excluded_lookalikes: ExcludedLookalike[];
}

/**
 * One frame of the path.
 *
 * Schemas: path_bundle.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface PathFrame {
    /** @minLength 1 */
    frame_id: string;
    /** @minimum 0 */
    frame_index: number;
    /** @uniqueItems true */
    atom_map_ids: number[];
    elements: string[];
    geometry: number[][];
    energies: Record<string, EnergyChannel | null>;
    geometry_ref?: string | null;
    converged?: boolean | null;
}

/**
 * PES2TS PathBundle field semantics (E:/Calculations/AI4S_ML_Studys/PES2TS/pes2ts_core/contracts/core.py, read-only reference; no PES2TS code is imported).
 *
 * Schemas: path_bundle.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 * @rule frames[i].frame_index === i
 */
export interface PathBundle {
    schema_name: "PathBundle";
    schema_version: "pes2ts_contracts_v1";
    /** @minLength 1 */
    object_id: string;
    /** @format date-time */
    created_at: string;
    producer: Record<string, unknown>;
    input_refs: unknown[];
    /** @pattern ^[0-9a-f]{64}$ */
    content_sha256: Sha256Hex;
    status: PathBundleStatus;
    /** @minLength 1 */
    reaction_id: string;
    /** @minLength 1 */
    case_id: string;
    /** @minLength 1 */
    plan_id: string;
    /** @minLength 1 */
    candidate_id: string;
    /** @minLength 1 */
    execution_id: string;
    acp_task_id: string | null;
    /** @uniqueItems true */
    atom_map_ids: number[];
    /** @minimum 1 */
    n_atoms: number;
    /** @minLength 1 */
    energy_reference: string;
    frames: PathFrame[];
    supersedes: string | null;
    extensions?: Record<string, unknown>;
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface PrepAtom {
    /** @minimum 0 */
    atom_id: number;
    /** @minLength 1 */
    element: string;
    /** @minimum 0 */
    isotope: number;
    formal_charge: number;
    /** @minimum 0 */
    radical_electrons: number;
    /** @minLength 1 */
    chiral_tag: string;
    /**
     * @maxItems 4
     * @uniqueItems true
     */
    chiral_neighbors: number[];
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepAtomMapEntry {
    /**
     * @minItems 2
     * @maxItems 2
     */
    source: PrepAtomRef;
    /**
     * @minItems 2
     * @maxItems 2
     */
    target: PrepAtomRef;
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface PrepBond {
    /**
     * @minItems 2
     * @maxItems 2
     */
    atoms: number[];
    order: 1 | 1.5 | 2 | 3 | 4;
    /** @minLength 1 */
    stereo: string;
    /** @maxItems 2 */
    stereo_atoms: number[];
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepCoverage {
    status: "ready" | "partial";
    /** @minLength 1 */
    ruleset_version: string;
    /** @minimum 0 */
    candidates: number;
    /** @minimum 0 */
    deduplicated: number;
    truncated: boolean;
    bounds: Record<string, unknown>;
    scope: string[];
    rules: Record<string, unknown>[];
    frontier: Record<string, unknown>[];
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface PrepDiagnostic {
    /** @minLength 1 */
    code: string;
    /** @minLength 1 */
    message: string;
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepReference {
    /** @minLength 1 */
    reference_id: string;
    /** @minLength 1 */
    scenario_id: string;
    /** @minLength 1 */
    step_id: string;
    direction: "forward" | "reverse";
    marking: Record<string, number>;
    bystanders: Record<string, number>;
    witness: string[];
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepIntent {
    /** @minLength 1 */
    intent_id: string;
    kind: "species_minimum" | "ts_search";
    /** @minLength 1 */
    compute_equivalence_key: string;
    /** @uniqueItems true */
    dependencies: string[];
    /** @minLength 1 */
    species_id?: string;
    /** @minLength 1 */
    step_id?: string;
    /** @minLength 1 */
    path_id?: string;
    reference_groups?: PrepReference[];
    coordinates?: PrepNetEdits;
    inputs?: Record<string, string>;
    outputs?: Record<string, string>;
    atom_map?: PrepAtomMapEntry[];
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepInventoryScenario {
    /** @minLength 1 */
    scenario_id: string;
    marking: Record<string, number>;
    /** @minLength 1 */
    assumption: string;
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepPathFlow {
    source: "rule" | "llm" | "flower" | "bookkeeper";
    representation: "native_moves" | "derived_moves" | "net_edits_only";
    /** @minItems 1 */
    moves?: PrepElectronMove[];
    /** @minLength 1 */
    model_revision?: string;
    /** @minLength 1 */
    checkpoint_id?: string;
    seed?: number;
    /** @minimum 1 */
    sampling_budget?: number;
    model_score?: number;
    evidence_refs?: string[];
    /** @minLength 1 */
    reason?: string;
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepPathInstance {
    inputs: Record<string, string>;
    outputs: Record<string, string>;
    /** @minItems 1 */
    atom_map: PrepAtomMapEntry[];
    edits: PrepNetEdits;
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface PrepPath {
    /** @minLength 1 */
    path_id: string;
    /** @minLength 1 */
    mechanism: string;
    /** @minimum 1 */
    molecularity: number;
    evidence_state: "hypothesis";
    /** @minLength 1 */
    region?: string;
    /** @minLength 1 */
    proposal_id?: string;
    electron_flow?: PrepPathFlow;
    instance?: PrepPathInstance;
    /** @minLength 1 */
    flow_signature?: string;
    stereo_constraints?: string[];
    stereo_assignment?: PrepStereoEdit[];
    /** @minLength 1 */
    grouping_hypothesis?: string;
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepProvenance {
    /** @minLength 1 */
    reaction_id: string;
    mode: "predict" | "explain";
    /** @minLength 1 */
    input_sha256: string;
    /** @minLength 1 */
    parent_graph?: string;
    /** @minLength 1 */
    proposal_id?: string;
    observation_guided?: boolean;
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface PrepSpecies {
    /** @minLength 1 */
    species_id: string;
    /** @minLength 1 */
    smiles: string;
    /** @minLength 1 */
    connectivity_key: string;
    /** @minItems 1 */
    atoms: PrepAtom[];
    bonds: PrepBond[];
    charge: number;
    /** @minimum 1 */
    multiplicity?: number | null;
    spin_multiplicities?: number[];
}

/**
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface PrepTransition {
    /** @minLength 1 */
    step_id: string;
    inputs: Record<string, string>;
    outputs: Record<string, string>;
    /** @minItems 1 */
    atom_map: PrepAtomMapEntry[];
    edits: PrepNetEdits;
    /** @minItems 1 */
    paths: PrepPath[];
    /** @minLength 1 */
    rule_id: string;
    reversible: boolean;
}

/**
 * Immutable, balanced candidate reaction network.
 *
 * Schemas: rph.reaction_graph.v2
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 */
export interface ReactionGraphV2 {
    schema_version: "rph.reaction_graph.v2";
    /** @minLength 1 */
    graph_id: string;
    /** @minLength 1 */
    topology_id: string;
    context: Record<string, unknown>;
    species: Record<string, PrepSpecies>;
    transitions: Record<string, PrepTransition>;
    initial_marking: Record<string, number>;
    /** @minItems 1 */
    inventory_scenarios: PrepInventoryScenario[];
    compute_intents: PrepIntent[];
    effective_channels: Record<string, unknown>[];
    coverage: PrepCoverage;
    diagnostics: PrepDiagnostic[];
    provenance: PrepProvenance;
    observations?: Record<string, unknown>;
}

/**
 * The four pieces of evidence a human review verdict is bound to.
 *
 * Schemas: states.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface ReviewEvidence {
    /** @minLength 1 */
    reviewer: string | null;
    /** @format date-time */
    reviewed_at: string | null;
    /** @pattern ^(?:sha256:)?[0-9a-f]{64}$ */
    content_sha256: string | null;
    /** @minLength 1 */
    event_id: string | null;
}

/**
 * The two review axes plus the evidence they are bound to.
 *
 * Schemas: states.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 * @rule unreviewed_is_draft: if-condition must hold
 * @rule draft_is_unreviewed: if-condition must hold
 * @rule flagged_is_in_review: if-condition must hold
 * @rule in_review_is_flagged: if-condition must hold
 * @rule decided_is_verified_or_rejected: if-condition must hold
 * @rule verified_needs_complete_evidence: if-condition must hold
 * @rule rejected_needs_complete_evidence: if-condition must hold
 * @rule flagged_needs_complete_evidence: if-condition must hold
 */
export interface ReviewState {
    lifecycle_stage: LifecycleStage;
    review_verdict: ReviewVerdict;
    evidence: ReviewEvidence;
}

/**
 * One selected candidate frame.
 *
 * Schemas: seed_proposal.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface SelectedFrame {
    /** @minimum 1 */
    rank?: number;
    /** @minLength 1 */
    frame_id: string;
    score?: number;
    score_unit?: string;
    reason?: string;
    /** @pattern ^[0-9a-f]{64}$ */
    geometry_sha256?: Sha256Hex;
}

/**
 * PES2TS SeedProposal field semantics (E:/Calculations/AI4S_ML_Studys/PES2TS/pes2ts_core/contracts/core.py, read-only reference; no PES2TS code is imported).
 *
 * Schemas: seed_proposal.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 * @rule accepted_proposal_selects_a_frame: An accepted proposal must contain at least one candidate.
 * @rule rejected_proposal_selects_nothing: A rejected proposal cannot contain candidates.
 */
export interface SeedProposal {
    schema_name: "SeedProposal";
    schema_version: "pes2ts_contracts_v1";
    /** @minLength 1 */
    object_id: string;
    /** @format date-time */
    created_at: string;
    producer: Record<string, unknown>;
    input_refs: unknown[];
    /** @pattern ^[0-9a-f]{64}$ */
    content_sha256: Sha256Hex;
    status: SeedProposalStatus;
    /** @minLength 1 */
    reaction_id: string;
    /** @minLength 1 */
    case_id: string;
    /** @minLength 1 */
    path_id: string;
    /** @pattern ^[0-9a-f]{64}$ */
    path_content_sha256?: string | null;
    path_status: PathBundleStatus;
    /** @minLength 1 */
    ranking_version: string;
    /** @minLength 1 */
    rule: string;
    /** @minimum 1 */
    top_k: number;
    selection_source: SelectionSource;
    selected_frames: SelectedFrame[];
    rejected_reason: string | null;
    review_note?: string | null;
    extensions?: Record<string, unknown>;
}

/**
 * Evidence of one validation stage.
 *
 * Schemas: validation_result.v1
 * @additionalProperties allow -- unknown fields are tolerated on read by the schema
 */
export interface StageEvidence {
    /** @minLength 1 */
    status?: string;
    acp_task_id?: string | null;
    execution_id?: string | null;
    attempt_id?: string | null;
    /** @pattern ^[0-9a-f]{64}$ */
    result_manifest_sha256?: Sha256Hex;
    /** @pattern ^[0-9a-f]{64}$ */
    protocol_sha256?: Sha256Hex;
    /** @pattern ^[0-9a-f]{64}$ */
    source_ts_geometry_sha256?: Sha256Hex;
    source_frame_id?: string | null;
    /** @pattern ^[0-9a-f]{64}$ */
    optimized_geometry_sha256?: Sha256Hex;
    first_order_saddle?: boolean | null;
    /** @minimum 0 */
    imaginary_mode_count?: number | null;
    endpoint_reached?: string | null;
}

/**
 * Result of mapping one legacy record through the ID/status crosswalk (contracts/crosswalk/legacy-status-crosswalk.v1.json, evaluated by acp_contracts.crosswalk).
 *
 * Schemas: status_crosswalk.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 * @rule at_least_one_axis_block: unconditional assertion
 */
export interface StatusCrosswalkResult {
    schema_version: "status_crosswalk.v1";
    review: ReviewState | null;
    computation: ComputationEvidenceState | null;
    legacy_provenance: LegacyProvenance;
}

/**
 * PES2TS ValidationResult field semantics (E:/Calculations/AI4S_ML_Studys/PES2TS/pes2ts_core/contracts/core.py, read-only reference; no PES2TS code is imported).
 *
 * Schemas: validation_result.v1
 * @additionalProperties forbid -- unknown fields are rejected by the schema (not by this type)
 * @rule passed_is_bound_to_its_inputs: A passed validation is bound to the exact content it validated: path digest, proposal digest, source frame and source geometry are all present.
 * @rule source_frame_matches_optts_source: source_frame_id === optts.source_frame_id
 */
export interface ValidationResult {
    schema_name: "ValidationResult";
    schema_version: "pes2ts_contracts_v1";
    /** @minLength 1 */
    object_id: string;
    /** @format date-time */
    created_at: string;
    producer: Record<string, unknown>;
    input_refs: unknown[];
    /** @pattern ^[0-9a-f]{64}$ */
    content_sha256: Sha256Hex;
    status: ValidationStatus;
    /** @minLength 1 */
    reaction_id: string;
    /** @minLength 1 */
    case_id: string;
    /** @minLength 1 */
    path_id: string;
    /** @minLength 1 */
    proposal_id: string;
    /** @pattern ^[0-9a-f]{64}$ */
    path_content_sha256?: string | null;
    /** @pattern ^[0-9a-f]{64}$ */
    proposal_content_sha256?: string | null;
    /** @minLength 1 */
    source_frame_id?: string | null;
    /** @pattern ^[0-9a-f]{64}$ */
    source_geometry_sha256?: string | null;
    optts: StageEvidence;
    frequency: StageEvidence;
    irc_forward: StageEvidence;
    irc_reverse: StageEvidence;
    validation_note: string | null;
    extensions?: Record<string, unknown>;
}

