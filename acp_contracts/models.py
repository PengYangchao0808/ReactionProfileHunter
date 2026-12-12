"""GENERATED - do not edit.

Pydantic v2 models of the contracts source (RPH/contracts/schemas/*.schema.json)
plus the embedded ID/status crosswalk
(RPH/contracts/crosswalk/legacy-status-crosswalk.v1.json).
Generator: packages/acp-contracts/tools/generate.py (acp-contracts 0.1.0, deterministic).
Regenerate: python packages/acp-contracts/tools/generate.py
Zero-diff gate: packages/acp-contracts/tests/test_acp_contracts_generated.py regenerates
this module and compares bytes.  Never edit it by hand; edit the schemas.

Source SHA-256 at generation time (LF-normalised text of each source file):
    cli_envelope.v1.schema.json                    33c30b073f68118c54a31293cd5ba0919d696f8b7df5e63261b517acda12460e
    computation_asset.v1.schema.json               9254b0d34af6c2b0e1d9c048fa8fc1057524308459e431ec636e61f3f329b402
    compute_spec.v1.schema.json                    8877469a647330fc4c867a4a70691486dbd5519b8a85cff4bf0a625b249d4f3b
    legacy_status_crosswalk.v1.schema.json         ebebeb49a95b2afabdfa40d7f7ba3c2f4d21f2327df04dfce811034e90cc062c
    path_bundle.v1.schema.json                     a2c13213ecf4eba621cc02f088c8aaab12513148893e9f246f61a90dd2426ec6
    rph.electron_flow_proposal.v1.schema.json      631b15f23fbf2e94154822a5188cc75a13ade52d71cc599ff7d33e4e663bdc63
    rph.reaction_graph.v2.schema.json              5945ab2cbb241b67749fa20a5dd79e386d6789b39fef5ab82db70277c9f690aa
    seed_proposal.v1.schema.json                   c306c13e9822df5516abf19cf6c1bf21ba00b3789f66b0dbcd7e5ee5754fb548
    states.v1.schema.json                          66b87d8158089c986e421404193eee51991e17c8ee21c6d4116d614a5c40939c
    status_crosswalk.v1.schema.json                b5f7f2ebb9030fbb79566d1c6d94fa958b968cd6882cbeab075c0765e3424468
    validation_result.v1.schema.json               733f4eeddb513e1fa5ac034fd144cb451fdd70202a2670bbcd82343733f0eedc
    crosswalk/legacy-status-crosswalk.v1.json      c84de94b989cc3db8947c4bcacb223c3e60d756d5d84d974e21bbc7d9f43ea38

JSON Schema -> Pydantic v2 (strict JSON typing, see acp_contracts/_schema_runtime.py):
additionalProperties false -> extra="forbid", otherwise extra="allow"; cross-field rules
(allOf / if / then / x-* extensions) are model_validator rules that see the model as plain
data.  Constructs outside the supported subset make the generator raise; nothing is
approximated.
"""

from __future__ import annotations

import json as _json
import typing as _t

from pydantic import BaseModel as _BaseModel, ConfigDict as _ConfigDict, Field as _Field
from pydantic import model_validator as _model_validator

from acp_contracts import _schema_runtime as _rt

_M = _rt.MISSING

__all__ = [
    "IrcEndpoints",
    "AssetEvidence",
    "AssetFileEntry",
    "CanonicalAxes",
    "CliEnvelope",
    "CliEnvelopeError",
    "ElectronicState",
    "EngineReported",
    "ComputationAsset",
    "ComputationAssetFile",
    "ComputationEvidenceState",
    "ExecutionPolicy",
    "InputArtifact",
    "OutputLocation",
    "ComputeSpec",
    "Condition",
    "ContradictionRule",
    "PrepElectronEndpoint",
    "PrepElectronMove",
    "PrepBondEdit",
    "PrepChargeEdit",
    "PrepRadicalEdit",
    "PrepStereoEdit",
    "PrepNetEdits",
    "PrepElectronStep",
    "ElectronFlowProposalV1",
    "Energy",
    "EnergyChannel",
    "EvidenceFields",
    "ExcludedLookalike",
    "ExecutionModeRule",
    "ExecutionStateRule",
    "LegacyProvenance",
    "Verdict",
    "ReviewRule",
    "Source",
    "ValidationStateRule",
    "LegacyStatusCrosswalk",
    "PathFrame",
    "PathBundle",
    "PrepAtom",
    "PrepAtomMapEntry",
    "PrepBond",
    "PrepCoverage",
    "PrepDiagnostic",
    "PrepReference",
    "PrepIntent",
    "PrepInventoryScenario",
    "PrepPathFlow",
    "PrepPathInstance",
    "PrepPath",
    "PrepProvenance",
    "PrepSpecies",
    "PrepTransition",
    "ReactionGraphV2",
    "ReviewEvidence",
    "ReviewState",
    "SelectedFrame",
    "SeedProposal",
    "StageEvidence",
    "StatusCrosswalkResult",
    "ValidationResult",
    "Level",
    "JobType",
    "SpeciesRole",
    "AssetStatus",
    "AssetExecutionMode",
    "RelativePath",
    "Digest",
    "FileRole",
    "Sha256Hex",
    "SafeRelativePath",
    "AxisValues",
    "SourceSystemId",
    "RuleId",
    "LifecycleStage",
    "ReviewVerdict",
    "ExecutionState",
    "ValidationState",
    "ExecutionMode",
    "PathBundleStatus",
    "PrepAtomRef",
    "SeedProposalStatus",
    "SelectionSource",
    "ValidationStatus",
    "EnergyKind",
    "EnsembleScope",
    "CROSSWALK",
    "CROSSWALK_JSON",
    "SCHEMA_SHA256",
]

# -- enum and scalar definitions (shared verbatim between schemas) ------------------

Level = _t.Literal['L4', 'L3', 'L2', 'L1']
JobType = _t.Literal['conformer_search', 'geometry_opt', 'ts_opt', 'frequency', 'single_point', 'irc', 'peb_scan', 'path_scan']
SpeciesRole = _t.Literal['precursor', 'active_species', 'dipolarophile', 'complex', 'intermediate', 'ts', 'product', 'byproduct', 'spectator']
AssetStatus = _t.Literal['pending', 'running', 'done', 'failed', 'missing', 'superseded', 'skipped']
AssetExecutionMode = _t.Literal['real', 'dry_run', 'skeleton']
RelativePath = _t.Annotated[_rt.JsonString, _rt.reject_patterns('^/', '\\\\', '^[A-Za-z]:', '(^|/)\\.{1,2}(/|$)'), _Field(min_length=1)]
Digest = _t.Annotated[_rt.JsonString, _Field(pattern='^(?:sha256:)?[0-9a-f]{64}$')]
FileRole = _t.Literal['input', 'deck', 'optimized', 'log', 'output', 'endpoint', 'ensemble', 'ensemble_energies', 'evidence', 'manifest', 'diagnostics']
Sha256Hex = _t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')]
SafeRelativePath = _t.Annotated[_rt.JsonString, _Field(pattern='^[A-Za-z0-9_][A-Za-z0-9_.+-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.+-]*)*/?$')]
AxisValues = _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST, _Field(min_length=1)]
SourceSystemId = _t.Annotated[_rt.JsonString, _Field(pattern='^[a-z0-9_]+(\\.[a-z0-9_]+)*$')]
RuleId = _t.Annotated[_rt.JsonString, _Field(pattern='^[A-Za-z0-9_]+(\\.[A-Za-z0-9_*]+)+$')]
LifecycleStage = _t.Literal['draft', 'in_review', 'decided']
ReviewVerdict = _t.Literal['unreviewed', 'flagged', 'verified', 'rejected']
ExecutionState = _t.Literal['pending', 'running', 'completed', 'failed', 'cancelled', 'skipped', 'unknown']
ValidationState = _t.Literal['not_run', 'incomplete', 'passed', 'failed']
ExecutionMode = _t.Literal['real', 'dry_run', 'skeleton', 'unknown']
PathBundleStatus = _t.Literal['unchecked', 'usable', 'unusable', 'needs_review']
PrepAtomRef = _t.Annotated[list[_t.Union[_t.Annotated[_rt.JsonString, _Field(min_length=1)], _t.Annotated[_rt.JsonInteger, _Field(ge=0)]]], _rt.STRICT_LIST, _Field(min_length=2, max_length=2)]
SeedProposalStatus = _t.Literal['accepted', 'rejected', 'needs_review']
SelectionSource = _t.Literal['ranking', 'human', 'validation']
ValidationStatus = _t.Literal['not_run', 'incomplete', 'passed', 'failed']
EnergyKind = _t.Literal['electronic_energy', 'relative_energy', 'barrier', 'reference_energy']
EnsembleScope = _t.Literal['single_conformer', 'conformer_ensemble', 'not_applicable']

# -- schema digests (sha256 of each source file at generation time) ------------------
SCHEMA_SHA256: _t.Final[dict[str, str]] = {
    "cli_envelope.v1": "33c30b073f68118c54a31293cd5ba0919d696f8b7df5e63261b517acda12460e",
    "computation_asset.v1": "9254b0d34af6c2b0e1d9c048fa8fc1057524308459e431ec636e61f3f329b402",
    "compute_spec.v1": "8877469a647330fc4c867a4a70691486dbd5519b8a85cff4bf0a625b249d4f3b",
    "legacy_status_crosswalk.v1": "ebebeb49a95b2afabdfa40d7f7ba3c2f4d21f2327df04dfce811034e90cc062c",
    "path_bundle.v1": "a2c13213ecf4eba621cc02f088c8aaab12513148893e9f246f61a90dd2426ec6",
    "rph.electron_flow_proposal.v1": "631b15f23fbf2e94154822a5188cc75a13ade52d71cc599ff7d33e4e663bdc63",
    "rph.reaction_graph.v2": "5945ab2cbb241b67749fa20a5dd79e386d6789b39fef5ab82db70277c9f690aa",
    "seed_proposal.v1": "c306c13e9822df5516abf19cf6c1bf21ba00b3789f66b0dbcd7e5ee5754fb548",
    "states.v1": "66b87d8158089c986e421404193eee51991e17c8ee21c6d4116d614a5c40939c",
    "status_crosswalk.v1": "b5f7f2ebb9030fbb79566d1c6d94fa958b968cd6882cbeab075c0765e3424468",
    "validation_result.v1": "733f4eeddb513e1fa5ac034fd144cb451fdd70202a2670bbcd82343733f0eedc",
}

# -- cross-field rules (JSON Schema allOf / if / then / x-* extensions) ---------------

def _rules_CliEnvelope(d: dict) -> None:
    if ((not _rt.is_obj(d) or d.get('ok', _M) is _M or (_rt.eq(d['ok'], True)))):
        if not (
            (not _rt.is_obj(d) or d.get('exit_code', _M) is _M or (_rt.eq(d['exit_code'], 0)))
            and (not _rt.is_obj(d) or d.get('error', _M) is _M or (_rt.eq(d['error'], None)))
        ):
            raise ValueError(
                "cli_envelope.v1: rule 'ok_true_means_exit_zero_and_no_error' violated: A successful command "
                "exits 0 and carries no error object."
            )
    if ((not _rt.is_obj(d) or d.get('ok', _M) is _M or (_rt.eq(d['ok'], False)))):
        if not (
            (not _rt.is_obj(d) or d.get('exit_code', _M) is _M or (_rt.one_of(d['exit_code'], (1, 2, 3, 4, 5),)))
            and (not _rt.is_obj(d) or d.get('error', _M) is _M or (_rt.is_obj(d['error'])))
        ):
            raise ValueError(
                "cli_envelope.v1: rule 'not_ok_means_nonzero_exit_and_error' violated: A failed command exits "
                "1..5 and carries an error object."
            )
    if ((not _rt.is_obj(d) or d.get('exit_code', _M) is _M or (_rt.eq(d['exit_code'], 4)))):
        if not (
            not _rt.is_obj(d)
            or d.get('error', _M) is _M
            or (
                ((not _rt.is_obj(d['error']) or d['error'].get('retryable', _M) is _M or (_rt.eq(d['error']['retryable'], True))))
            )
        ):
            raise ValueError(
                "cli_envelope.v1: rule 'exit_4_is_retryable' violated: Exit code 4 (transient external failure) "
                "is the only retryable outcome."
            )
    if ((not _rt.is_obj(d) or d.get('exit_code', _M) is _M or (_rt.one_of(d['exit_code'], (0, 1, 2, 3, 5),)))):
        if not (
            not _rt.is_obj(d)
            or d.get('error', _M) is _M
            or (
                ((not _rt.is_obj(d['error']) or d['error'].get('retryable', _M) is _M or (_rt.eq(d['error']['retryable'], False))))
            )
        ):
            raise ValueError(
                "cli_envelope.v1: rule 'other_exit_codes_are_not_retryable' violated: Every other exit code is "
                "not retryable (0 has no error object at all)."
            )

def _rules_ComputationAsset(d: dict) -> None:
    if (
        d.get('execution_mode', _M) is not _M
        and (not _rt.is_obj(d) or d.get('execution_mode', _M) is _M or (_rt.eq(d['execution_mode'], 'real')))
    ):
        if not ((not _rt.is_obj(d) or d.get('synthetic', _M) is _M or (_rt.eq(d['synthetic'], False)))):
            raise ValueError(
                "computation_asset.v1: rule 'real_is_not_synthetic' violated: the then-branch of the schema rule "
                "does not hold"
            )
    if (
        d.get('execution_mode', _M) is not _M
        and (
            not _rt.is_obj(d)
            or d.get('execution_mode', _M) is _M
            or (_rt.one_of(d['execution_mode'], ('dry_run', 'skeleton'),))
        )
    ):
        if not ((not _rt.is_obj(d) or d.get('synthetic', _M) is _M or (_rt.eq(d['synthetic'], True)))):
            raise ValueError(
                "computation_asset.v1: rule 'dry_run_and_skeleton_are_synthetic' violated: the then-branch of the "
                "schema rule does not hold"
            )
    if (
        d.get('execution_mode', _M) is not _M
        and (
            not _rt.is_obj(d)
            or d.get('execution_mode', _M) is _M
            or (_rt.one_of(d['execution_mode'], ('real', 'dry_run', 'skeleton'),))
        )
    ):
        if not (
            not _rt.is_obj(d)
            or d.get('files', _M) is _M
            or (
                ((not _rt.is_array(d['files']) or all(_it.get('sha256', _M) is not _M and (not _rt.is_obj(_it) or _it.get('sha256', _M) is _M or (_rt.is_str(_it['sha256']) and (not _rt.is_str(_it['sha256']) or _rt.matches(_it['sha256'], '^(?:sha256:)?[0-9a-f]{64}$')))) for _it in d['files'])))
            )
        ):
            raise ValueError(
                "computation_asset.v1: rule 'written_assets_declare_file_digests' violated: An asset with an "
                "explicit execution_mode declares a SHA-256 for every file."
            )
    if (
        d.get('execution_mode', _M) is not _M
        and (not _rt.is_obj(d) or d.get('execution_mode', _M) is _M or (_rt.eq(d['execution_mode'], 'real')))
    ):
        if not (
            d.get('input_digest', _M) is not _M
            and d.get('output_digest', _M) is not _M
            and d.get('input_fingerprint', _M) is not _M
            and d.get('observed_engine_version', _M) is not _M
            and d.get('electronic_state', _M) is not _M
            and d.get('engine_reported', _M) is not _M
            and d.get('energy', _M) is not _M
            and d.get('geometry_ref', _M) is not _M
            and d.get('atom_order_ref', _M) is not _M
        ):
            raise ValueError(
                "computation_asset.v1: rule 'real_assets_carry_rule_a2_fields' violated: the then-branch of the "
                "schema rule does not hold"
            )
    if (
        d.get('execution_mode', _M) is not _M
        and (not _rt.is_obj(d) or d.get('execution_mode', _M) is _M or (_rt.eq(d['execution_mode'], 'real')))
    ):
        if not (
            not _rt.is_obj(d)
            or d.get('files', _M) is _M
            or (
                ((not _rt.is_array(d['files']) or all(_it.get('artifact_ref', _M) is not _M and _it.get('sha256', _M) is not _M and _it.get('size_bytes', _M) is not _M and _it.get('mime_type', _M) is not _M and _it.get('role', _M) is not _M and (not _rt.is_obj(_it) or _it.get('artifact_ref', _M) is _M or (_rt.is_str(_it['artifact_ref']))) and (not _rt.is_obj(_it) or _it.get('sha256', _M) is _M or (_rt.is_str(_it['sha256']) and (not _rt.is_str(_it['sha256']) or _rt.matches(_it['sha256'], '^(?:sha256:)?[0-9a-f]{64}$')))) and (not _rt.is_obj(_it) or _it.get('size_bytes', _M) is _M or (_rt.is_int(_it['size_bytes']))) and (not _rt.is_obj(_it) or _it.get('mime_type', _M) is _M or (_rt.is_str(_it['mime_type']) and (not _rt.is_str(_it['mime_type']) or len(_it['mime_type']) >= 1))) and (not _rt.is_obj(_it) or _it.get('role', _M) is _M or (_rt.one_of(_it['role'], ('input', 'deck', 'optimized', 'log', 'output', 'endpoint', 'ensemble', 'ensemble_energies', 'evidence', 'manifest', 'diagnostics'),) and _rt.is_str(_it['role']))) for _it in d['files'])))
            )
        ):
            raise ValueError(
                "computation_asset.v1: rule 'real_assets_declare_complete_file_records' violated: the then-branch "
                "of the schema rule does not hold"
            )
    if (
        d.get('execution_mode', _M) is not _M
        and d.get('status', _M) is not _M
        and (not _rt.is_obj(d) or d.get('execution_mode', _M) is _M or (_rt.eq(d['execution_mode'], 'real')))
        and (not _rt.is_obj(d) or d.get('status', _M) is _M or (_rt.eq(d['status'], 'done')))
    ):
        if not (
            (not _rt.is_obj(d) or d.get('input_digest', _M) is _M or (_rt.is_str(d['input_digest'])))
            and (not _rt.is_obj(d) or d.get('output_digest', _M) is _M or (_rt.is_str(d['output_digest'])))
            and (not _rt.is_obj(d) or d.get('input_fingerprint', _M) is _M or (_rt.is_str(d['input_fingerprint'])))
            and (not _rt.is_obj(d) or d.get('geometry_ref', _M) is _M or (_rt.is_str(d['geometry_ref'])))
            and (not _rt.is_obj(d) or d.get('energy', _M) is _M or (_rt.is_obj(d['energy'])))
        ):
            raise ValueError(
                "computation_asset.v1: rule 'done_real_assets_are_digest_bound' violated: A done real asset binds "
                "its input, output and fingerprint digests and carries an energy record."
            )
    if "files" in d:
        _rt.unique_by(d["files"], ('artifact_ref',), "files_unique_by_artifact_ref", "computation_asset.v1")

def _rules_ComputationAssetFile(d: dict) -> None:
    if "assets" in d:
        _rt.unique_by(d["assets"], ('asset_id',), "assets_unique_by_asset_id", "computation_asset.v1")

def _rules_ComputationEvidenceState(d: dict) -> None:
    if (
        not _rt.is_obj(d)
        or d.get('execution_mode', _M) is _M
        or (_rt.one_of(d['execution_mode'], ('dry_run', 'skeleton'),))
    ):
        if not (
            not _rt.is_obj(d)
            or d.get('validation_state', _M) is _M
            or (_rt.one_of(d['validation_state'], ('not_run', 'incomplete', 'failed'),))
        ):
            raise ValueError(
                "states.v1, status_crosswalk.v1: rule 'non_real_evidence_is_never_validated' violated: Evidence "
                "whose execution_mode is dry_run or skeleton can never carry validation_state `passed`: a dry run "
                "or a skeleton check is never scientifically validated as real (runbook T04-A; RPH decision "
                "D-015/D-016). `synthetic` in RPH is the derived boolean `execution_mode != real` "
                "(rph_core/v5/planning/assets.py build_asset), so it is covered by the same rule. `unknown` is "
                "not forbidden here: the axes are orthogonal and a validator may record a passed validation of "
                "evidence whose production mode the record does not carry; that `passed` is then the validator's "
                "statement, never inferred from the execution."
            )

def _rules_LegacyStatusCrosswalk(d: dict) -> None:
    if "sources" in d:
        _rt.unique_by(d["sources"], ('source_system',), "sources_unique_by_source_system", "legacy_status_crosswalk.v1")

def _rules_PathBundle(d: dict) -> None:
    if "frames" in d:
        _rt.sequence_index(d["frames"], "frame_index", "frames_sequence_index", "path_bundle.v1")

def _rules_ReviewState(d: dict) -> None:
    if ((not _rt.is_obj(d) or d.get('review_verdict', _M) is _M or (_rt.eq(d['review_verdict'], 'unreviewed')))):
        if not ((not _rt.is_obj(d) or d.get('lifecycle_stage', _M) is _M or (_rt.eq(d['lifecycle_stage'], 'draft')))):
            raise ValueError(
                "states.v1: rule 'unreviewed_is_draft' violated: the then-branch of the schema rule does not hold"
            )
    if ((not _rt.is_obj(d) or d.get('lifecycle_stage', _M) is _M or (_rt.eq(d['lifecycle_stage'], 'draft')))):
        if not ((not _rt.is_obj(d) or d.get('review_verdict', _M) is _M or (_rt.eq(d['review_verdict'], 'unreviewed')))):
            raise ValueError(
                "states.v1: rule 'draft_is_unreviewed' violated: the then-branch of the schema rule does not hold"
            )
    if ((not _rt.is_obj(d) or d.get('review_verdict', _M) is _M or (_rt.eq(d['review_verdict'], 'flagged')))):
        if not ((not _rt.is_obj(d) or d.get('lifecycle_stage', _M) is _M or (_rt.eq(d['lifecycle_stage'], 'in_review')))):
            raise ValueError(
                "states.v1: rule 'flagged_is_in_review' violated: the then-branch of the schema rule does not "
                "hold"
            )
    if ((not _rt.is_obj(d) or d.get('lifecycle_stage', _M) is _M or (_rt.eq(d['lifecycle_stage'], 'in_review')))):
        if not ((not _rt.is_obj(d) or d.get('review_verdict', _M) is _M or (_rt.eq(d['review_verdict'], 'flagged')))):
            raise ValueError(
                "states.v1: rule 'in_review_is_flagged' violated: the then-branch of the schema rule does not "
                "hold"
            )
    if ((not _rt.is_obj(d) or d.get('lifecycle_stage', _M) is _M or (_rt.eq(d['lifecycle_stage'], 'decided')))):
        if not (
            not _rt.is_obj(d)
            or d.get('review_verdict', _M) is _M
            or (_rt.one_of(d['review_verdict'], ('verified', 'rejected'),))
        ):
            raise ValueError(
                "states.v1: rule 'decided_is_verified_or_rejected' violated: the then-branch of the schema rule "
                "does not hold"
            )
    if ((not _rt.is_obj(d) or d.get('review_verdict', _M) is _M or (_rt.eq(d['review_verdict'], 'verified')))):
        if not (
            not _rt.is_obj(d)
            or d.get('evidence', _M) is _M
            or (
                d['evidence'].get('reviewer', _M) is not _M
                and d['evidence'].get('reviewed_at', _M) is not _M
                and d['evidence'].get('content_sha256', _M) is not _M
                and d['evidence'].get('event_id', _M) is not _M
                and (
                    not _rt.is_obj(d['evidence'])
                    or d['evidence'].get('reviewer', _M) is _M
                    or (_rt.is_str(d['evidence']['reviewer']))
                )
                and (
                    not _rt.is_obj(d['evidence'])
                    or d['evidence'].get('reviewed_at', _M) is _M
                    or (_rt.is_str(d['evidence']['reviewed_at']))
                )
                and (
                    not _rt.is_obj(d['evidence'])
                    or d['evidence'].get('content_sha256', _M) is _M
                    or (_rt.is_str(d['evidence']['content_sha256']))
                )
                and (
                    not _rt.is_obj(d['evidence'])
                    or d['evidence'].get('event_id', _M) is _M
                    or (_rt.is_str(d['evidence']['event_id']))
                )
            )
        ):
            raise ValueError(
                "states.v1: rule 'verified_needs_complete_evidence' violated: the then-branch of the schema rule "
                "does not hold"
            )
    if ((not _rt.is_obj(d) or d.get('review_verdict', _M) is _M or (_rt.eq(d['review_verdict'], 'rejected')))):
        if not (
            not _rt.is_obj(d)
            or d.get('evidence', _M) is _M
            or (
                d['evidence'].get('reviewer', _M) is not _M
                and d['evidence'].get('reviewed_at', _M) is not _M
                and d['evidence'].get('content_sha256', _M) is not _M
                and d['evidence'].get('event_id', _M) is not _M
                and (
                    not _rt.is_obj(d['evidence'])
                    or d['evidence'].get('reviewer', _M) is _M
                    or (_rt.is_str(d['evidence']['reviewer']))
                )
                and (
                    not _rt.is_obj(d['evidence'])
                    or d['evidence'].get('reviewed_at', _M) is _M
                    or (_rt.is_str(d['evidence']['reviewed_at']))
                )
                and (
                    not _rt.is_obj(d['evidence'])
                    or d['evidence'].get('content_sha256', _M) is _M
                    or (_rt.is_str(d['evidence']['content_sha256']))
                )
                and (
                    not _rt.is_obj(d['evidence'])
                    or d['evidence'].get('event_id', _M) is _M
                    or (_rt.is_str(d['evidence']['event_id']))
                )
            )
        ):
            raise ValueError(
                "states.v1: rule 'rejected_needs_complete_evidence' violated: the then-branch of the schema rule "
                "does not hold"
            )
    if ((not _rt.is_obj(d) or d.get('review_verdict', _M) is _M or (_rt.eq(d['review_verdict'], 'flagged')))):
        if not (
            not _rt.is_obj(d)
            or d.get('evidence', _M) is _M
            or (
                d['evidence'].get('reviewer', _M) is not _M
                and d['evidence'].get('reviewed_at', _M) is not _M
                and d['evidence'].get('content_sha256', _M) is not _M
                and d['evidence'].get('event_id', _M) is not _M
                and (
                    not _rt.is_obj(d['evidence'])
                    or d['evidence'].get('reviewer', _M) is _M
                    or (_rt.is_str(d['evidence']['reviewer']))
                )
                and (
                    not _rt.is_obj(d['evidence'])
                    or d['evidence'].get('reviewed_at', _M) is _M
                    or (_rt.is_str(d['evidence']['reviewed_at']))
                )
                and (
                    not _rt.is_obj(d['evidence'])
                    or d['evidence'].get('content_sha256', _M) is _M
                    or (_rt.is_str(d['evidence']['content_sha256']))
                )
                and (
                    not _rt.is_obj(d['evidence'])
                    or d['evidence'].get('event_id', _M) is _M
                    or (_rt.is_str(d['evidence']['event_id']))
                )
            )
        ):
            raise ValueError(
                "states.v1: rule 'flagged_needs_complete_evidence' violated: the then-branch of the schema rule "
                "does not hold"
            )

def _rules_SeedProposal(d: dict) -> None:
    if ((not _rt.is_obj(d) or d.get('status', _M) is _M or (_rt.eq(d['status'], 'accepted')))):
        if not (
            not _rt.is_obj(d)
            or d.get('selected_frames', _M) is _M
            or ((not _rt.is_array(d['selected_frames']) or len(d['selected_frames']) >= 1))
        ):
            raise ValueError(
                "seed_proposal.v1: rule 'accepted_proposal_selects_a_frame' violated: An accepted proposal must "
                "contain at least one candidate."
            )
    if ((not _rt.is_obj(d) or d.get('status', _M) is _M or (_rt.eq(d['status'], 'rejected')))):
        if not (
            not _rt.is_obj(d)
            or d.get('selected_frames', _M) is _M
            or ((not _rt.is_array(d['selected_frames']) or len(d['selected_frames']) <= 0))
        ):
            raise ValueError(
                "seed_proposal.v1: rule 'rejected_proposal_selects_nothing' violated: A rejected proposal cannot "
                "contain candidates."
            )

def _rules_StatusCrosswalkResult(d: dict) -> None:
    if not (
        ((not _rt.is_obj(d) or d.get('review', _M) is _M or (_rt.is_obj(d['review']))))
        or ((not _rt.is_obj(d) or d.get('computation', _M) is _M or (_rt.is_obj(d['computation']))))
    ):
        raise ValueError(
            "status_crosswalk.v1: rule 'at_least_one_axis_block' violated: A crosswalk result always says "
            "something: at least one of `review` and `computation` is present."
        )

def _rules_ValidationResult(d: dict) -> None:
    if ((not _rt.is_obj(d) or d.get('status', _M) is _M or (_rt.eq(d['status'], 'passed')))):
        if not (
            d.get('path_content_sha256', _M) is not _M
            and d.get('proposal_content_sha256', _M) is not _M
            and d.get('source_frame_id', _M) is not _M
            and d.get('source_geometry_sha256', _M) is not _M
            and (not _rt.is_obj(d) or d.get('path_content_sha256', _M) is _M or (_rt.is_str(d['path_content_sha256'])))
            and (
                not _rt.is_obj(d)
                or d.get('proposal_content_sha256', _M) is _M
                or (_rt.is_str(d['proposal_content_sha256']))
            )
            and (not _rt.is_obj(d) or d.get('source_frame_id', _M) is _M or (_rt.is_str(d['source_frame_id'])))
            and (
                not _rt.is_obj(d)
                or d.get('source_geometry_sha256', _M) is _M
                or (_rt.is_str(d['source_geometry_sha256']))
            )
        ):
            raise ValueError(
                "validation_result.v1: rule 'passed_is_bound_to_its_inputs' violated: A passed validation is "
                "bound to the exact content it validated: path digest, proposal digest, source frame and source "
                "geometry are all present."
            )
    _rt.equal_fields(d, "source_frame_id", "optts.source_frame_id", "source_frame_matches_optts_source", "validation_result.v1")

# -- generated models ---------------------------------------------------------------

class IrcEndpoints(_BaseModel):
    """IrcEndpoints"""
    model_config = _ConfigDict(extra="allow")
    forward: _t.Optional[_rt.JsonString] = None
    reverse: _t.Optional[_rt.JsonString] = None

class AssetEvidence(_BaseModel):
    """Evidence of an asset."""
    model_config = _ConfigDict(extra="allow")
    natoms: _t.Annotated[_rt.JsonInteger, _Field(ge=0)] = None
    atom_count: _t.Annotated[_rt.JsonInteger, _Field(ge=0)] = None
    charges: _t.Annotated[list[_rt.JsonNumber], _rt.STRICT_LIST] = None
    charge_model: _rt.JsonString = None
    bond_orders: dict[_rt.JsonString, _rt.JsonNumber] = None
    reaction_center_atoms: _t.Annotated[list[_t.Annotated[_rt.JsonInteger, _Field(ge=0)]], _rt.STRICT_LIST] = None
    reaction_center_bonds: _t.Annotated[list[_t.Annotated[list[_t.Annotated[_rt.JsonInteger, _Field(ge=0)]], _rt.STRICT_LIST]], _rt.STRICT_LIST] = None
    reaction_center_bonds_index_space: _rt.JsonString = None
    frequencies_cm1: _t.Annotated[list[_rt.JsonNumber], _rt.STRICT_LIST] = None
    imaginary_frequencies_cm1: _t.Annotated[list[_rt.JsonNumber], _rt.STRICT_LIST] = None
    n_imag: _t.Annotated[_rt.JsonInteger, _Field(ge=0)] = None
    ts_mode_valid: _rt.JsonBoolean = None
    irc_endpoints: IrcEndpoints = None
    endpoint_ok: _rt.JsonBoolean = None
    identity_ok: _rt.JsonBoolean = None
    directions: _rt.JsonString = None
    optimization_converged: _rt.JsonBoolean = None
    converged: _rt.JsonBoolean = None
    gradient_norm_hartree_per_bohr: _rt.JsonNumber = None
    forming_distances_angstrom: _t.Annotated[list[_rt.JsonNumber], _rt.STRICT_LIST] = None
    center_angle_degree: _rt.JsonNumber = None
    n_conformers: _t.Annotated[_rt.JsonInteger, _Field(ge=0)] = None
    n_retained: _t.Annotated[_rt.JsonInteger, _Field(ge=0)] = None
    relative_energies_kcal: _t.Annotated[list[_rt.JsonNumber], _rt.STRICT_LIST] = None
    retention_rule: _rt.JsonString = None
    energy_window_kcal: _rt.JsonNumber = None
    deduplicate: _rt.JsonBoolean = None
    homo_hartree: _rt.JsonNumber = None
    lumo_hartree: _rt.JsonNumber = None
    homo_lumo_gap_hartree: _rt.JsonNumber = None
    wall_time_s: _t.Optional[_rt.JsonNumber] = None
    energy_source: _rt.JsonString = None
    engine_status: _rt.JsonString = None
    synthetic: _rt.JsonBoolean = None
    skipped: _rt.JsonBoolean = None
    reason: _rt.JsonString = None
    error: _rt.JsonString = None
    integrity_errors: _t.Annotated[list[_rt.JsonString], _rt.STRICT_LIST] = None
    superseded_by: _rt.JsonString = None
    superseded_reason: _rt.JsonString = None
    refinement_manifest: _rt.JsonString = None

class AssetFileEntry(_BaseModel):
    """One declared file of an asset."""
    model_config = _ConfigDict(extra="allow")
    kind: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    path: _t.Annotated[_rt.JsonString, _rt.reject_patterns('^/', '\\\\', '^[A-Za-z]:', '(^|/)\\.{1,2}(/|$)'), _Field(min_length=1)]
    sha256: _t.Annotated[_rt.JsonString, _Field(pattern='^(?:sha256:)?[0-9a-f]{64}$')] = None
    artifact_ref: _t.Annotated[_rt.JsonString, _Field(pattern='\\S')] = None
    size_bytes: _t.Annotated[_rt.JsonInteger, _Field(ge=0)] = None
    mime_type: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    role: _t.Literal['input', 'deck', 'optimized', 'log', 'output', 'endpoint', 'ensemble', 'ensemble_energies', 'evidence', 'manifest', 'diagnostics'] = None

class CanonicalAxes(_BaseModel):
    """The legal values of the five canonical axes."""
    model_config = _ConfigDict(extra="forbid")
    lifecycle_stage: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST, _Field(min_length=1)]
    review_verdict: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST, _Field(min_length=1)]
    execution_state: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST, _Field(min_length=1)]
    validation_state: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST, _Field(min_length=1)]
    execution_mode: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST, _Field(min_length=1)]

class CliEnvelope(_BaseModel):
    """The single JSON object a command prints on stdout with `--json`, for success and failure alike (runbook T06 section 9.2: one line on stdout, logs on stderr)."""
    model_config = _ConfigDict(extra="allow")
    schema_version: _t.Literal['rph.compute.envelope.v1']
    command: _t.Union[_t.Annotated[_rt.JsonString, _Field(min_length=1)], None]
    ok: _rt.JsonBoolean
    exit_code: _t.Annotated[_t.Literal[0, 1, 2, 3, 4, 5], _rt.NOT_BOOL]
    request_id: _t.Optional[_t.Annotated[_rt.JsonString, _Field(pattern='\\S')]]
    error: _t.Optional[CliEnvelopeError]
    data: _t.Any
    @_model_validator(mode="after")
    def _contract_rules(self) -> "CliEnvelope":
        _rules_CliEnvelope(self.model_dump(exclude_unset=True))
        return self

class CliEnvelopeError(_BaseModel):
    """Null on success."""
    model_config = _ConfigDict(extra="allow")
    code: _t.Annotated[_rt.JsonString, _Field(pattern='^[a-z][a-z0-9_]*$')]
    message: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    retryable: _rt.JsonBoolean
    details: dict[_rt.JsonString, _t.Any]

class ElectronicState(_BaseModel):
    """Explicit electronic state of a real asset (rule A4: never defaulted)."""
    model_config = _ConfigDict(extra="allow")
    charge: _rt.JsonInteger
    multiplicity: _t.Annotated[_rt.JsonInteger, _Field(ge=1)]

class EngineReported(_BaseModel):
    """What the QC engine itself reported about completion (execution semantics, not a scientific verdict)."""
    model_config = _ConfigDict(extra="allow")
    terminated_normally: _rt.JsonBoolean
    optimization_converged: _t.Optional[_rt.JsonBoolean]
    n_imaginary: _t.Annotated[_rt.JsonInteger, _Field(ge=0)]

class ComputationAsset(_BaseModel):
    """One computation asset entry of `qc_asset.v1.json`."""
    model_config = _ConfigDict(extra="allow")
    asset_id: _t.Annotated[_rt.JsonString, _Field(pattern='\\S')]
    job_key: _rt.JsonString = None
    obligation_id: _t.Optional[_rt.JsonString] = None
    run_id: _t.Optional[_rt.JsonString] = None
    species_id: _t.Optional[_rt.JsonString] = None
    step_id: _t.Optional[_rt.JsonString] = None
    pathway_id: _t.Optional[_rt.JsonString] = None
    conformer_id: _t.Optional[_rt.JsonString] = None
    profile_id: _t.Optional[_rt.JsonString] = None
    level: _t.Literal['L4', 'L3', 'L2', 'L1']
    job_type: _t.Literal['conformer_search', 'geometry_opt', 'ts_opt', 'frequency', 'single_point', 'irc', 'peb_scan', 'path_scan']
    job_spec: _t.Optional[_rt.JsonString] = None
    job_spec_options: dict[_rt.JsonString, _t.Any] = None
    role: _t.Literal['precursor', 'active_species', 'dipolarophile', 'complex', 'intermediate', 'ts', 'product', 'byproduct', 'spectator']
    status: _t.Literal['pending', 'running', 'done', 'failed', 'missing', 'superseded', 'skipped']
    attempt: _t.Annotated[_rt.JsonInteger, _Field(ge=1)] = None
    execution_mode: _t.Literal['real', 'dry_run', 'skeleton'] = None
    synthetic: _rt.JsonBoolean = None
    geometry_sha256: _rt.JsonString
    geometry_ref: _t.Optional[_rt.JsonString] = None
    atom_order_ref: _rt.JsonString = None
    input_digest: _t.Optional[_rt.JsonString] = None
    output_digest: _t.Optional[_rt.JsonString] = None
    input_fingerprint: _t.Optional[_rt.JsonString] = None
    observed_engine_version: _t.Optional[_t.Annotated[_rt.JsonString, _Field(min_length=1)]] = None
    engine: _rt.JsonString
    engine_version: _t.Optional[_rt.JsonString] = None
    electronic_state: ElectronicState = None
    engine_reported: EngineReported = None
    units: dict[_rt.JsonString, _t.Any]
    files: _t.Annotated[list[AssetFileEntry], _rt.STRICT_LIST]
    energy: _t.Optional[dict[_rt.JsonString, _t.Any]] = None
    evidence: AssetEvidence
    error: _t.Optional[_rt.JsonString] = None
    created_utc: _rt.JsonString = None
    optional: _rt.JsonBoolean = None
    method_label: _t.Optional[_rt.JsonString] = None
    conformer_scope: _t.Optional[_rt.JsonString] = None
    charge: _t.Optional[_rt.JsonInteger] = None
    multiplicity: _t.Optional[_rt.JsonInteger] = None
    superseded_by: _rt.JsonString = None
    @_model_validator(mode="after")
    def _contract_rules(self) -> "ComputationAsset":
        _rules_ComputationAsset(self.model_dump(exclude_unset=True))
        return self

class ComputationAssetFile(_BaseModel):
    """Read model of `qc_asset.v1.json`, the RPH-C computation asset file (rph_core/v5/contracts.py validate_qc_asset, rph_core/v5/planning/assets.py build_asset / build_asset_file, execu..."""
    model_config = _ConfigDict(extra="allow")
    schema_version: _t.Literal['qc_asset.v1']
    run_id: _t.Optional[_rt.JsonString]
    profile_id: _rt.JsonString
    graph_id: _t.Optional[_rt.JsonString] = None
    level: _t.Literal['L4', 'L3', 'L2', 'L1', None] = None
    units: dict[_rt.JsonString, _t.Any] = None
    created_utc: _rt.JsonString = None
    assets: _t.Annotated[list[ComputationAsset], _rt.STRICT_LIST]
    @_model_validator(mode="after")
    def _contract_rules(self) -> "ComputationAssetFile":
        _rules_ComputationAssetFile(self.model_dump(exclude_unset=True))
        return self

class ComputationEvidenceState(_BaseModel):
    """Orthogonal state axes."""
    model_config = _ConfigDict(extra="allow")
    execution_state: _t.Literal['pending', 'running', 'completed', 'failed', 'cancelled', 'skipped', 'unknown']
    validation_state: _t.Literal['not_run', 'incomplete', 'passed', 'failed']
    execution_mode: _t.Literal['real', 'dry_run', 'skeleton', 'unknown']
    @_model_validator(mode="after")
    def _contract_rules(self) -> "ComputationEvidenceState":
        _rules_ComputationEvidenceState(self.model_dump(exclude_unset=True))
        return self

class ExecutionPolicy(_BaseModel):
    """How and by whom the capability is executed."""
    model_config = _ConfigDict(extra="forbid")
    provider: _t.Annotated[_rt.JsonString, _Field(pattern='\\S')]
    implementation_version: _t.Annotated[_rt.JsonString, _Field(pattern='\\S')]
    protocol_sha256: _t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')]
    execution_mode: _t.Literal['dry_run', 'offline-replay', 'real']

class InputArtifact(_BaseModel):
    """One content-addressed input file."""
    model_config = _ConfigDict(extra="forbid")
    artifact_id: _t.Annotated[_rt.JsonString, _Field(pattern='\\S')]
    relative_path: _t.Annotated[_rt.JsonString, _Field(pattern='^[A-Za-z0-9_][A-Za-z0-9_.+-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.+-]*)*/?$')]
    sha256: _t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')]

class OutputLocation(_BaseModel):
    """Where the provider writes results, relative to the request root."""
    model_config = _ConfigDict(extra="forbid")
    relative_path: _t.Annotated[_rt.JsonString, _Field(pattern='^[A-Za-z0-9_][A-Za-z0-9_.+-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.+-]*)*/?$')]

class ComputeSpec(_BaseModel):
    """ComputePort request (ComputeSpec v0), the shape fixed by COMPUTE_PORT_MAPPING.md section 5."""
    model_config = _ConfigDict(extra="forbid")
    schema_version: _t.Literal['1.0']
    request_id: _t.Annotated[_rt.JsonString, _Field(pattern='\\S')]
    capability_id: _t.Annotated[_rt.JsonString, _Field(pattern='^[a-z0-9][a-z0-9._-]*$')]
    execution_policy: ExecutionPolicy
    inputs: _t.Annotated[list[InputArtifact], _rt.STRICT_LIST]
    required_evidence: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(pattern='\\S')]], _rt.STRICT_LIST]
    output: OutputLocation

class Condition(_BaseModel):
    """A rule applies only when the record field at the dotted path equals this value."""
    model_config = _ConfigDict(extra="forbid")
    field: _t.Annotated[_rt.JsonString, _Field(pattern='\\S')]
    equals: _t.Optional[_t.Union[_rt.JsonString, _rt.JsonNumber, _rt.JsonBoolean]]

class ContradictionRule(_BaseModel):
    """A record field that contradicts the legacy mode downgrades the evidence mode (fail-closed)."""
    model_config = _ConfigDict(extra="forbid")
    id: _t.Annotated[_rt.JsonString, _Field(pattern='^[A-Za-z0-9_]+(\\.[A-Za-z0-9_*]+)+$')]
    source_system: _t.Annotated[_rt.JsonString, _Field(pattern='^[a-z0-9_]+(\\.[a-z0-9_]+)*$')]
    field: _t.Annotated[_rt.JsonString, _Field(pattern='\\S')]
    equals: _t.Optional[_t.Union[_rt.JsonString, _rt.JsonNumber, _rt.JsonBoolean]]
    legacy_mode: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    execution_mode: _t.Literal['real', 'dry_run', 'skeleton', 'unknown']
    note: _rt.JsonString

class PrepElectronEndpoint(_BaseModel):
    """PrepElectronEndpoint"""
    model_config = _ConfigDict(extra="forbid")
    kind: _t.Literal['atom', 'bond']
    atoms: _t.Annotated[list[_t.Annotated[list[_t.Union[_t.Annotated[_rt.JsonString, _Field(min_length=1)], _t.Annotated[_rt.JsonInteger, _Field(ge=0)]]], _rt.STRICT_LIST, _Field(min_length=2, max_length=2)]], _rt.STRICT_LIST, _Field(min_length=1, max_length=2)]

class PrepElectronMove(_BaseModel):
    """PrepElectronMove"""
    model_config = _ConfigDict(extra="forbid")
    source: PrepElectronEndpoint
    target: PrepElectronEndpoint
    electrons: _t.Annotated[_t.Literal[1, 2], _rt.NOT_BOOL]

class PrepBondEdit(_BaseModel):
    """PrepBondEdit"""
    model_config = _ConfigDict(extra="forbid")
    atoms: _t.Annotated[list[_t.Annotated[list[_t.Union[_t.Annotated[_rt.JsonString, _Field(min_length=1)], _t.Annotated[_rt.JsonInteger, _Field(ge=0)]]], _rt.STRICT_LIST, _Field(min_length=2, max_length=2)]], _rt.STRICT_LIST, _Field(min_length=2, max_length=2)]
    order: _t.Annotated[_t.Literal[0, 1, 1.5, 2, 3, 4], _rt.NOT_BOOL]

class PrepChargeEdit(_BaseModel):
    """PrepChargeEdit"""
    model_config = _ConfigDict(extra="forbid")
    atom: _t.Annotated[list[_t.Union[_t.Annotated[_rt.JsonString, _Field(min_length=1)], _t.Annotated[_rt.JsonInteger, _Field(ge=0)]]], _rt.STRICT_LIST, _Field(min_length=2, max_length=2)]
    charge: _rt.JsonInteger

class PrepRadicalEdit(_BaseModel):
    """PrepRadicalEdit"""
    model_config = _ConfigDict(extra="forbid")
    atom: _t.Annotated[list[_t.Union[_t.Annotated[_rt.JsonString, _Field(min_length=1)], _t.Annotated[_rt.JsonInteger, _Field(ge=0)]]], _rt.STRICT_LIST, _Field(min_length=2, max_length=2)]
    electrons: _t.Annotated[_rt.JsonInteger, _Field(ge=0)]

class PrepStereoEdit(_BaseModel):
    """PrepStereoEdit"""
    model_config = _ConfigDict(extra="forbid")
    atom: _t.Annotated[list[_t.Union[_t.Annotated[_rt.JsonString, _Field(min_length=1)], _t.Annotated[_rt.JsonInteger, _Field(ge=0)]]], _rt.STRICT_LIST, _Field(min_length=2, max_length=2)]
    tag: _t.Annotated[_rt.JsonString, _Field(min_length=1)]

class PrepNetEdits(_BaseModel):
    """PrepNetEdits"""
    model_config = _ConfigDict(extra="forbid")
    bonds: _t.Annotated[list[PrepBondEdit], _rt.STRICT_LIST] = None
    charges: _t.Annotated[list[PrepChargeEdit], _rt.STRICT_LIST] = None
    radicals: _t.Annotated[list[PrepRadicalEdit], _rt.STRICT_LIST] = None
    stereo: _t.Annotated[list[PrepStereoEdit], _rt.STRICT_LIST] = None

class PrepElectronStep(_BaseModel):
    """PrepElectronStep"""
    model_config = _ConfigDict(extra="forbid")
    participant_slots: dict[_rt.JsonString, _t.Annotated[_rt.JsonString, _Field(min_length=1)]]
    net_edits: PrepNetEdits = None
    moves: _t.Annotated[list[PrepElectronMove], _rt.STRICT_LIST, _Field(min_length=1)] = None
    reversible: _rt.JsonBoolean = None
    mechanism: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    region: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    grouping_hypothesis: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None

class ElectronFlowProposalV1(_BaseModel):
    """A revision-bound, unverified sequence of electron moves or proposed net changes."""
    model_config = _ConfigDict(extra="forbid", protected_namespaces=())
    schema_version: _t.Literal['rph.electron_flow_proposal.v1']
    starting_graph: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    source: _t.Literal['rule', 'llm', 'flower', 'bookkeeper']
    representation: _t.Literal['native_moves', 'derived_moves', 'net_edits_only']
    steps: _t.Annotated[list[PrepElectronStep], _rt.STRICT_LIST, _Field(min_length=1)]
    marking: dict[_rt.JsonString, _t.Annotated[_rt.JsonInteger, _Field(ge=1)]] = None
    observation_guided: _rt.JsonBoolean = None
    model_revision: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    checkpoint_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    seed: _rt.JsonInteger = None
    sampling_budget: _t.Annotated[_rt.JsonInteger, _Field(ge=1)] = None
    model_score: _rt.JsonNumber = None
    evidence_refs: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST] = None
    reason: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None

class Energy(_BaseModel):
    """Energy record of an asset."""
    model_config = _ConfigDict(extra="allow", protected_namespaces=())
    value: _t.Optional[_rt.JsonNumber] = None
    unit: _rt.JsonString = None
    kind: _t.Literal['electronic_energy', 'relative_energy', 'barrier', 'reference_energy'] = None
    model_profile_ref: _rt.JsonString = None
    reference: _rt.JsonString = None
    ensemble_scope: _t.Literal['single_conformer', 'conformer_ensemble', 'not_applicable'] = None
    method: _rt.JsonString = None
    basis: _t.Optional[_rt.JsonString] = None
    hartree: _t.Optional[_rt.JsonNumber] = None

class EnergyChannel(_BaseModel):
    """One energy channel of a frame."""
    model_config = _ConfigDict(extra="allow")
    value: _rt.JsonNumber
    unit: _t.Literal['hartree']
    method_id: _t.Optional[_rt.JsonString]

class EvidenceFields(_BaseModel):
    """Dotted path of each review evidence slot inside the adapter record; null when the source carries no such field."""
    model_config = _ConfigDict(extra="forbid")
    reviewer: _t.Optional[_rt.JsonString]
    reviewed_at: _t.Optional[_rt.JsonString]
    content_sha256: _t.Optional[_rt.JsonString]
    event_id: _t.Optional[_rt.JsonString]

class ExcludedLookalike(_BaseModel):
    """A legacy literal that looks like a review or validation verdict and must never be mapped to one."""
    model_config = _ConfigDict(extra="forbid")
    source_system: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    literal: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    not_a: _t.Literal['review_verdict', 'validation_state']
    reason: _t.Annotated[_rt.JsonString, _Field(min_length=1)]

class ExecutionModeRule(_BaseModel):
    """Explicit legacy execution-mode literals and the evidence mode each maps to; every other value maps to `otherwise`."""
    model_config = _ConfigDict(extra="forbid")
    id: _t.Annotated[_rt.JsonString, _Field(pattern='^[A-Za-z0-9_]+(\\.[A-Za-z0-9_*]+)+$')]
    source_system: _t.Annotated[_rt.JsonString, _Field(pattern='^[a-z0-9_]+(\\.[a-z0-9_]+)*$')]
    field: _t.Annotated[_rt.JsonString, _Field(pattern='\\S')]
    legacy_values: dict[_rt.JsonString, _t.Literal['real', 'dry_run', 'skeleton', 'unknown']]
    otherwise: _t.Literal['real', 'dry_run', 'skeleton', 'unknown']
    note: _rt.JsonString = None

class ExecutionStateRule(_BaseModel):
    """ExecutionStateRule"""
    model_config = _ConfigDict(extra="forbid")
    id: _t.Annotated[_rt.JsonString, _Field(pattern='^[A-Za-z0-9_]+(\\.[A-Za-z0-9_*]+)+$')]
    source_system: _t.Annotated[_rt.JsonString, _Field(pattern='^[a-z0-9_]+(\\.[a-z0-9_]+)*$')]
    legacy_status: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    when: Condition = None
    execution_state: _t.Literal['pending', 'running', 'completed', 'failed', 'cancelled', 'skipped', 'unknown']
    note: _rt.JsonString = None

class LegacyProvenance(_BaseModel):
    """Where the record came from and which crosswalk rules produced the result."""
    model_config = _ConfigDict(extra="forbid")
    source_system: _t.Annotated[_rt.JsonString, _Field(pattern='^[a-z0-9_]+(\\.[a-z0-9_]+)*$')]
    legacy_status: _t.Optional[_rt.JsonString]
    rule_ids: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST]
    missing_evidence: _t.Annotated[list[_t.Literal['reviewer', 'reviewed_at', 'content_sha256', 'event_id']], _rt.STRICT_LIST]
    notes: _t.Annotated[list[_rt.JsonString], _rt.STRICT_LIST]

class Verdict(_BaseModel):
    """The canonical (lifecycle_stage, review_verdict) pair a rule maps to."""
    model_config = _ConfigDict(extra="forbid")
    lifecycle_stage: _t.Literal['draft', 'in_review', 'decided']
    review_verdict: _t.Literal['unreviewed', 'flagged', 'verified', 'rejected']

class ReviewRule(_BaseModel):
    """How one legacy review status maps, with and without complete evidence."""
    model_config = _ConfigDict(extra="forbid")
    id: _t.Annotated[_rt.JsonString, _Field(pattern='^[A-Za-z0-9_]+(\\.[A-Za-z0-9_*]+)+$')]
    source_system: _t.Annotated[_rt.JsonString, _Field(pattern='^[a-z0-9_]+(\\.[a-z0-9_]+)*$')]
    legacy_status: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    decision_kind: _t.Literal['none', 'final', 'non_final']
    with_complete_evidence: _t.Union[Verdict, None]
    without_complete_evidence: Verdict
    note: _rt.JsonString

class Source(_BaseModel):
    """One legacy source system and where its status and evidence live."""
    model_config = _ConfigDict(extra="forbid")
    source_system: _t.Annotated[_rt.JsonString, _Field(pattern='^[a-z0-9_]+(\\.[a-z0-9_]+)*$')]
    kind: _t.Literal['review', 'computation']
    description: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    status_field: _t.Optional[_rt.JsonString] = None
    known_statuses: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST]
    human_guard: Condition = None
    evidence_fields: EvidenceFields = None
    evidence_notes: dict[_rt.JsonString, _rt.JsonString] = None
    source_refs: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST]
    source_verified: _t.Literal['read', 'cited_only']

class ValidationStateRule(_BaseModel):
    """ValidationStateRule"""
    model_config = _ConfigDict(extra="forbid")
    id: _t.Annotated[_rt.JsonString, _Field(pattern='^[A-Za-z0-9_]+(\\.[A-Za-z0-9_*]+)+$')]
    source_system: _t.Annotated[_rt.JsonString, _Field(pattern='^[a-z0-9_]+(\\.[a-z0-9_]+)*$')]
    legacy_status: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    when: Condition = None
    validation_state: _t.Literal['not_run', 'incomplete', 'passed', 'failed']
    note: _rt.JsonString = None

class LegacyStatusCrosswalk(_BaseModel):
    """Shape of the crosswalk data document contracts/crosswalk/legacy-status-crosswalk.v1.json."""
    model_config = _ConfigDict(extra="forbid")
    schema_version: _t.Literal['legacy-status-crosswalk.v1']
    description: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    canonical_axes: CanonicalAxes
    evidence_slots: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST, _Field(min_length=4)]
    rules: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST, _Field(min_length=1)]
    non_interchangeable: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST, _Field(min_length=2)]
    sources: _t.Annotated[list[Source], _rt.STRICT_LIST]
    review_rules: _t.Annotated[list[ReviewRule], _rt.STRICT_LIST]
    execution_state_rules: _t.Annotated[list[ExecutionStateRule], _rt.STRICT_LIST]
    validation_state_rules: _t.Annotated[list[ValidationStateRule], _rt.STRICT_LIST]
    execution_mode_rules: _t.Annotated[list[ExecutionModeRule], _rt.STRICT_LIST]
    execution_mode_contradictions: _t.Annotated[list[ContradictionRule], _rt.STRICT_LIST]
    excluded_lookalikes: _t.Annotated[list[ExcludedLookalike], _rt.STRICT_LIST]
    @_model_validator(mode="after")
    def _contract_rules(self) -> "LegacyStatusCrosswalk":
        _rules_LegacyStatusCrosswalk(self.model_dump(exclude_unset=True))
        return self

class PathFrame(_BaseModel):
    """One frame of the path."""
    model_config = _ConfigDict(extra="allow")
    frame_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    frame_index: _t.Annotated[_rt.JsonInteger, _Field(ge=0)]
    atom_map_ids: _t.Annotated[list[_t.Annotated[_rt.JsonInteger, _Field(ge=1)]], _rt.STRICT_LIST, _rt.unique_items]
    elements: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST]
    geometry: _t.Annotated[list[_t.Annotated[list[_rt.JsonNumber], _rt.STRICT_LIST]], _rt.STRICT_LIST]
    energies: dict[_rt.JsonString, _t.Union[EnergyChannel, None]]
    geometry_ref: _t.Optional[_rt.JsonString] = None
    converged: _t.Optional[_rt.JsonBoolean] = None

class PathBundle(_BaseModel):
    """PES2TS PathBundle field semantics (E:/Calculations/AI4S_ML_Studys/PES2TS/pes2ts_core/contracts/core.py, read-only reference; no PES2TS code is imported)."""
    model_config = _ConfigDict(extra="forbid")
    schema_name: _t.Literal['PathBundle']
    schema_version: _t.Literal['pes2ts_contracts_v1']
    object_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    created_at: _t.Annotated[_rt.JsonString, _rt.iso8601]
    producer: dict[_rt.JsonString, _t.Any]
    input_refs: _t.Annotated[list[_t.Any], _rt.STRICT_LIST]
    content_sha256: _t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')]
    status: _t.Literal['unchecked', 'usable', 'unusable', 'needs_review']
    reaction_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    case_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    plan_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    candidate_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    execution_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    acp_task_id: _t.Optional[_rt.JsonString]
    atom_map_ids: _t.Annotated[list[_t.Annotated[_rt.JsonInteger, _Field(ge=1)]], _rt.STRICT_LIST, _rt.unique_items]
    n_atoms: _t.Annotated[_rt.JsonInteger, _Field(ge=1)]
    energy_reference: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    frames: _t.Annotated[list[PathFrame], _rt.STRICT_LIST]
    supersedes: _t.Optional[_rt.JsonString]
    extensions: dict[_rt.JsonString, _t.Any] = None
    @_model_validator(mode="after")
    def _contract_rules(self) -> "PathBundle":
        _rules_PathBundle(self.model_dump(exclude_unset=True))
        return self

class PrepAtom(_BaseModel):
    """PrepAtom"""
    model_config = _ConfigDict(extra="allow")
    atom_id: _t.Annotated[_rt.JsonInteger, _Field(ge=0)]
    element: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    isotope: _t.Annotated[_rt.JsonInteger, _Field(ge=0)]
    formal_charge: _rt.JsonInteger
    radical_electrons: _t.Annotated[_rt.JsonInteger, _Field(ge=0)]
    chiral_tag: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    chiral_neighbors: _t.Annotated[list[_t.Annotated[_rt.JsonInteger, _Field(ge=0)]], _rt.STRICT_LIST, _rt.unique_items, _Field(max_length=4)]

class PrepAtomMapEntry(_BaseModel):
    """PrepAtomMapEntry"""
    model_config = _ConfigDict(extra="forbid")
    source: _t.Annotated[list[_t.Union[_t.Annotated[_rt.JsonString, _Field(min_length=1)], _t.Annotated[_rt.JsonInteger, _Field(ge=0)]]], _rt.STRICT_LIST, _Field(min_length=2, max_length=2)]
    target: _t.Annotated[list[_t.Union[_t.Annotated[_rt.JsonString, _Field(min_length=1)], _t.Annotated[_rt.JsonInteger, _Field(ge=0)]]], _rt.STRICT_LIST, _Field(min_length=2, max_length=2)]

class PrepBond(_BaseModel):
    """PrepBond"""
    model_config = _ConfigDict(extra="allow")
    atoms: _t.Annotated[list[_t.Annotated[_rt.JsonInteger, _Field(ge=0)]], _rt.STRICT_LIST, _Field(min_length=2, max_length=2)]
    order: _t.Annotated[_t.Literal[1, 1.5, 2, 3, 4], _rt.NOT_BOOL]
    stereo: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    stereo_atoms: _t.Annotated[list[_t.Annotated[_rt.JsonInteger, _Field(ge=0)]], _rt.STRICT_LIST, _Field(max_length=2)]

class PrepCoverage(_BaseModel):
    """PrepCoverage"""
    model_config = _ConfigDict(extra="forbid")
    status: _t.Literal['ready', 'partial']
    ruleset_version: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    candidates: _t.Annotated[_rt.JsonInteger, _Field(ge=0)]
    deduplicated: _t.Annotated[_rt.JsonInteger, _Field(ge=0)]
    truncated: _rt.JsonBoolean
    bounds: dict[_rt.JsonString, _t.Any]
    scope: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST]
    rules: _t.Annotated[list[dict[_rt.JsonString, _t.Any]], _rt.STRICT_LIST]
    frontier: _t.Annotated[list[dict[_rt.JsonString, _t.Any]], _rt.STRICT_LIST]

class PrepDiagnostic(_BaseModel):
    """PrepDiagnostic"""
    model_config = _ConfigDict(extra="allow")
    code: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    message: _t.Annotated[_rt.JsonString, _Field(min_length=1)]

class PrepReference(_BaseModel):
    """PrepReference"""
    model_config = _ConfigDict(extra="forbid")
    reference_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    scenario_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    step_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    direction: _t.Literal['forward', 'reverse']
    marking: dict[_rt.JsonString, _t.Annotated[_rt.JsonInteger, _Field(ge=1)]]
    bystanders: dict[_rt.JsonString, _t.Annotated[_rt.JsonInteger, _Field(ge=1)]]
    witness: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST]

class PrepIntent(_BaseModel):
    """PrepIntent"""
    model_config = _ConfigDict(extra="forbid")
    intent_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    kind: _t.Literal['species_minimum', 'ts_search']
    compute_equivalence_key: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    dependencies: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST, _rt.unique_items]
    species_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    step_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    path_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    reference_groups: _t.Annotated[list[PrepReference], _rt.STRICT_LIST] = None
    coordinates: PrepNetEdits = None
    inputs: dict[_rt.JsonString, _t.Annotated[_rt.JsonString, _Field(min_length=1)]] = None
    outputs: dict[_rt.JsonString, _t.Annotated[_rt.JsonString, _Field(min_length=1)]] = None
    atom_map: _t.Annotated[list[PrepAtomMapEntry], _rt.STRICT_LIST] = None

class PrepInventoryScenario(_BaseModel):
    """PrepInventoryScenario"""
    model_config = _ConfigDict(extra="forbid")
    scenario_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    marking: dict[_rt.JsonString, _t.Annotated[_rt.JsonInteger, _Field(ge=1)]]
    assumption: _t.Annotated[_rt.JsonString, _Field(min_length=1)]

class PrepPathFlow(_BaseModel):
    """PrepPathFlow"""
    model_config = _ConfigDict(extra="forbid", protected_namespaces=())
    source: _t.Literal['rule', 'llm', 'flower', 'bookkeeper']
    representation: _t.Literal['native_moves', 'derived_moves', 'net_edits_only']
    moves: _t.Annotated[list[PrepElectronMove], _rt.STRICT_LIST, _Field(min_length=1)] = None
    model_revision: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    checkpoint_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    seed: _rt.JsonInteger = None
    sampling_budget: _t.Annotated[_rt.JsonInteger, _Field(ge=1)] = None
    model_score: _rt.JsonNumber = None
    evidence_refs: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST] = None
    reason: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None

class PrepPathInstance(_BaseModel):
    """PrepPathInstance"""
    model_config = _ConfigDict(extra="forbid")
    inputs: dict[_rt.JsonString, _t.Annotated[_rt.JsonString, _Field(min_length=1)]]
    outputs: dict[_rt.JsonString, _t.Annotated[_rt.JsonString, _Field(min_length=1)]]
    atom_map: _t.Annotated[list[PrepAtomMapEntry], _rt.STRICT_LIST, _Field(min_length=1)]
    edits: PrepNetEdits

class PrepPath(_BaseModel):
    """PrepPath"""
    model_config = _ConfigDict(extra="allow")
    path_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    mechanism: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    molecularity: _t.Annotated[_rt.JsonInteger, _Field(ge=1)]
    evidence_state: _t.Literal['hypothesis']
    region: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    proposal_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    electron_flow: PrepPathFlow = None
    instance: PrepPathInstance = None
    flow_signature: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    stereo_constraints: _t.Annotated[list[_t.Annotated[_rt.JsonString, _Field(min_length=1)]], _rt.STRICT_LIST] = None
    stereo_assignment: _t.Annotated[list[PrepStereoEdit], _rt.STRICT_LIST] = None
    grouping_hypothesis: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None

class PrepProvenance(_BaseModel):
    """PrepProvenance"""
    model_config = _ConfigDict(extra="forbid")
    reaction_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    mode: _t.Literal['predict', 'explain']
    input_sha256: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    parent_graph: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    proposal_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    observation_guided: _rt.JsonBoolean = None

class PrepSpecies(_BaseModel):
    """PrepSpecies"""
    model_config = _ConfigDict(extra="allow")
    species_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    smiles: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    connectivity_key: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    atoms: _t.Annotated[list[PrepAtom], _rt.STRICT_LIST, _Field(min_length=1)]
    bonds: _t.Annotated[list[PrepBond], _rt.STRICT_LIST]
    charge: _rt.JsonInteger
    multiplicity: _t.Optional[_t.Annotated[_rt.JsonInteger, _Field(ge=1)]] = None
    spin_multiplicities: _t.Annotated[list[_t.Annotated[_rt.JsonInteger, _Field(ge=1)]], _rt.STRICT_LIST] = None

class PrepTransition(_BaseModel):
    """PrepTransition"""
    model_config = _ConfigDict(extra="forbid")
    step_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    inputs: dict[_rt.JsonString, _t.Annotated[_rt.JsonString, _Field(min_length=1)]]
    outputs: dict[_rt.JsonString, _t.Annotated[_rt.JsonString, _Field(min_length=1)]]
    atom_map: _t.Annotated[list[PrepAtomMapEntry], _rt.STRICT_LIST, _Field(min_length=1)]
    edits: PrepNetEdits
    paths: _t.Annotated[list[PrepPath], _rt.STRICT_LIST, _Field(min_length=1)]
    rule_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    reversible: _rt.JsonBoolean

class ReactionGraphV2(_BaseModel):
    """Immutable, balanced candidate reaction network."""
    model_config = _ConfigDict(extra="forbid")
    schema_version: _t.Literal['rph.reaction_graph.v2']
    graph_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    topology_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    context: dict[_rt.JsonString, _t.Any]
    species: dict[_rt.JsonString, PrepSpecies]
    transitions: dict[_rt.JsonString, PrepTransition]
    initial_marking: dict[_rt.JsonString, _t.Annotated[_rt.JsonInteger, _Field(ge=1)]]
    inventory_scenarios: _t.Annotated[list[PrepInventoryScenario], _rt.STRICT_LIST, _Field(min_length=1)]
    compute_intents: _t.Annotated[list[PrepIntent], _rt.STRICT_LIST]
    effective_channels: _t.Annotated[list[dict[_rt.JsonString, _t.Any]], _rt.STRICT_LIST]
    coverage: PrepCoverage
    diagnostics: _t.Annotated[list[PrepDiagnostic], _rt.STRICT_LIST]
    provenance: PrepProvenance
    observations: dict[_rt.JsonString, _t.Any] = None

class ReviewEvidence(_BaseModel):
    """The four pieces of evidence a human review verdict is bound to."""
    model_config = _ConfigDict(extra="allow")
    reviewer: _t.Optional[_t.Annotated[_rt.JsonString, _Field(min_length=1)]]
    reviewed_at: _t.Optional[_t.Annotated[_rt.JsonString, _rt.iso8601]]
    content_sha256: _t.Optional[_t.Annotated[_rt.JsonString, _Field(pattern='^(?:sha256:)?[0-9a-f]{64}$')]]
    event_id: _t.Optional[_t.Annotated[_rt.JsonString, _Field(min_length=1)]]

class ReviewState(_BaseModel):
    """The two review axes plus the evidence they are bound to."""
    model_config = _ConfigDict(extra="allow")
    lifecycle_stage: _t.Literal['draft', 'in_review', 'decided']
    review_verdict: _t.Literal['unreviewed', 'flagged', 'verified', 'rejected']
    evidence: ReviewEvidence
    @_model_validator(mode="after")
    def _contract_rules(self) -> "ReviewState":
        _rules_ReviewState(self.model_dump(exclude_unset=True))
        return self

class SelectedFrame(_BaseModel):
    """One selected candidate frame."""
    model_config = _ConfigDict(extra="allow")
    rank: _t.Annotated[_rt.JsonInteger, _Field(ge=1)] = None
    frame_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    score: _rt.JsonNumber = None
    score_unit: _rt.JsonString = None
    reason: _rt.JsonString = None
    geometry_sha256: _t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')] = None

class SeedProposal(_BaseModel):
    """PES2TS SeedProposal field semantics (E:/Calculations/AI4S_ML_Studys/PES2TS/pes2ts_core/contracts/core.py, read-only reference; no PES2TS code is imported)."""
    model_config = _ConfigDict(extra="forbid")
    schema_name: _t.Literal['SeedProposal']
    schema_version: _t.Literal['pes2ts_contracts_v1']
    object_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    created_at: _t.Annotated[_rt.JsonString, _rt.iso8601]
    producer: dict[_rt.JsonString, _t.Any]
    input_refs: _t.Annotated[list[_t.Any], _rt.STRICT_LIST]
    content_sha256: _t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')]
    status: _t.Literal['accepted', 'rejected', 'needs_review']
    reaction_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    case_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    path_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    path_content_sha256: _t.Optional[_t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')]] = None
    path_status: _t.Literal['unchecked', 'usable', 'unusable', 'needs_review']
    ranking_version: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    rule: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    top_k: _t.Annotated[_rt.JsonInteger, _Field(ge=1)]
    selection_source: _t.Literal['ranking', 'human', 'validation']
    selected_frames: _t.Annotated[list[SelectedFrame], _rt.STRICT_LIST]
    rejected_reason: _t.Optional[_rt.JsonString]
    review_note: _t.Optional[_rt.JsonString] = None
    extensions: dict[_rt.JsonString, _t.Any] = None
    @_model_validator(mode="after")
    def _contract_rules(self) -> "SeedProposal":
        _rules_SeedProposal(self.model_dump(exclude_unset=True))
        return self

class StageEvidence(_BaseModel):
    """Evidence of one validation stage."""
    model_config = _ConfigDict(extra="allow")
    status: _t.Annotated[_rt.JsonString, _Field(min_length=1)] = None
    acp_task_id: _t.Optional[_rt.JsonString] = None
    execution_id: _t.Optional[_rt.JsonString] = None
    attempt_id: _t.Optional[_rt.JsonString] = None
    result_manifest_sha256: _t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')] = None
    protocol_sha256: _t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')] = None
    source_ts_geometry_sha256: _t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')] = None
    source_frame_id: _t.Optional[_rt.JsonString] = None
    optimized_geometry_sha256: _t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')] = None
    first_order_saddle: _t.Optional[_rt.JsonBoolean] = None
    imaginary_mode_count: _t.Optional[_t.Annotated[_rt.JsonInteger, _Field(ge=0)]] = None
    endpoint_reached: _t.Optional[_rt.JsonString] = None

class StatusCrosswalkResult(_BaseModel):
    """Result of mapping one legacy record through the ID/status crosswalk (contracts/crosswalk/legacy-status-crosswalk.v1.json, evaluated by acp_contracts.crosswalk)."""
    model_config = _ConfigDict(extra="forbid")
    schema_version: _t.Literal['status_crosswalk.v1']
    review: _t.Union[ReviewState, None]
    computation: _t.Union[ComputationEvidenceState, None]
    legacy_provenance: LegacyProvenance
    @_model_validator(mode="after")
    def _contract_rules(self) -> "StatusCrosswalkResult":
        _rules_StatusCrosswalkResult(self.model_dump(exclude_unset=True))
        return self

class ValidationResult(_BaseModel):
    """PES2TS ValidationResult field semantics (E:/Calculations/AI4S_ML_Studys/PES2TS/pes2ts_core/contracts/core.py, read-only reference; no PES2TS code is imported)."""
    model_config = _ConfigDict(extra="forbid")
    schema_name: _t.Literal['ValidationResult']
    schema_version: _t.Literal['pes2ts_contracts_v1']
    object_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    created_at: _t.Annotated[_rt.JsonString, _rt.iso8601]
    producer: dict[_rt.JsonString, _t.Any]
    input_refs: _t.Annotated[list[_t.Any], _rt.STRICT_LIST]
    content_sha256: _t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')]
    status: _t.Literal['not_run', 'incomplete', 'passed', 'failed']
    reaction_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    case_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    path_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    proposal_id: _t.Annotated[_rt.JsonString, _Field(min_length=1)]
    path_content_sha256: _t.Optional[_t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')]] = None
    proposal_content_sha256: _t.Optional[_t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')]] = None
    source_frame_id: _t.Optional[_t.Annotated[_rt.JsonString, _Field(min_length=1)]] = None
    source_geometry_sha256: _t.Optional[_t.Annotated[_rt.JsonString, _Field(pattern='^[0-9a-f]{64}$')]] = None
    optts: StageEvidence
    frequency: StageEvidence
    irc_forward: StageEvidence
    irc_reverse: StageEvidence
    validation_note: _t.Optional[_rt.JsonString]
    extensions: dict[_rt.JsonString, _t.Any] = None
    @_model_validator(mode="after")
    def _contract_rules(self) -> "ValidationResult":
        _rules_ValidationResult(self.model_dump(exclude_unset=True))
        return self

# -- embedded ID/status crosswalk --------------------------------------------------
# CROSSWALK_JSON is the canonical JSON text (acp.canonical-json.v1) of the crosswalk
# document, embedded as an ASCII string literal so the package needs no data files.
CROSSWALK_JSON: _t.Final[str] = (
    "{\"canonical_axes\":{\"execution_mode\":[\"real\",\"dry_run\",\"skeleton\",\"unknown\"],\"execution_state\":[\"pending\",\"running\",\"completed\",\"f"
    "ailed\",\"cancelled\",\"skipped\",\"unknown\"],\"lifecycle_stage\":[\"draft\",\"in_review\",\"decided\"],\"review_verdict\":[\"unreviewed\",\"flagged"
    "\",\"verified\",\"rejected\"],\"validation_state\":[\"not_run\",\"incomplete\",\"passed\",\"failed\"]},\"description\":\"Formal ID/status crosswalk (r"
    "unbook T04-A, closing blocker B11). Data, not code: acp_contracts.crosswalk evaluates this table. It maps legacy status literals of the existing syste"
    "ms onto the orthogonal axes of states.v1. The rules are: (1) legacy statuses of different systems are never interchangeable by name; (2) a record with"
    "out complete reviewer + time + content hash + event evidence is `unreviewed` and keeps its old status only in legacy_provenance; (3) a historical dry_"
    "run / skeleton / unknown asset is never `real`; (4) an execution that completed is never thereby scientifically validated. No legacy-status-crosswalk."
    "v0.json exists in this checkout, so this v1 table was derived from the runbook rules and the source literals cited per source; it was NOT reconciled a"
    "gainst a T03 v0 table.\",\"evidence_slots\":[\"reviewer\",\"reviewed_at\",\"content_sha256\",\"event_id\"],\"excluded_lookalikes\":[{\"literal\":\"acc"
    "epted\",\"not_a\":\"review_verdict\",\"reason\":\"An accepted asynchronous command (HTTP 202) is a queue state, not a review decision.\",\"source_syst"
    "em\":\"rph_service.command\"},{\"literal\":\"verified\",\"not_a\":\"review_verdict\",\"reason\":\"Ingest-saga step meaning the staged parts were hashe"
    "d and assembled (rph_service/ingest.py INGEST_STATES), not a review verdict.\",\"source_system\":\"rph_service.ingest\"},{\"literal\":\"verified\",\"n"
    "ot_a\":\"validation_state\",\"reason\":\"Files present and hash-matching; not a scientific validation.\",\"source_system\":\"rph_core_v5.integrity\"},"
    "{\"literal\":\"completed\",\"not_a\":\"validation_state\",\"reason\":\"The execution finished; that is never a validation pass.\",\"source_system\":\""
    "pes2ts.execution_record\"},{\"literal\":\"accepted\",\"not_a\":\"review_verdict\",\"reason\":\"A ranking or validation selection (selection_source may"
    " be `ranking`); not a human review.\",\"source_system\":\"pes2ts.seed_proposal\"},{\"literal\":\"approved\",\"not_a\":\"review_verdict\",\"reason\":\""
    "Per-pathway / per-step review_status of a projected reaction graph; pathways stay approved by template projection while the mechanism itself is machin"
    "e_candidate (rph_core/v5/mechanism/minimal/models.py).\",\"source_system\":\"rph_core_v5.graph\"}],\"execution_mode_contradictions\":[{\"equals\":true"
    ",\"execution_mode\":\"unknown\",\"field\":\"synthetic\",\"id\":\"rph_core_v5.asset.synthetic_with_real\",\"legacy_mode\":\"real\",\"note\":\"contradic"
    "tory_provenance: execution_mode=real together with the derived flag synthetic=true (validate_qc_asset rejects the combination) is not real evidence.\""
    ",\"source_system\":\"rph_core_v5.asset\"}],\"execution_mode_rules\":[{\"field\":\"execution_mode\",\"id\":\"rph_core_v5.asset.execution_mode\",\"legac"
    "y_values\":{\"dry_run\":\"dry_run\",\"real\":\"real\",\"skeleton\":\"skeleton\"},\"note\":\"An explicit valid mode wins (contracts.execution_mode_of)."
    " An absent or unrecognized mode is the adapted historical value `unknown` and is never real.\",\"otherwise\":\"unknown\",\"source_system\":\"rph_core_"
    "v5.asset\"},{\"field\":\"execution_mode\",\"id\":\"rph_service.command.execution_mode\",\"legacy_values\":{\"dry_run\":\"dry_run\",\"real\":\"real\","
    "\"skeleton\":\"skeleton\"},\"otherwise\":\"unknown\",\"source_system\":\"rph_service.command\"},{\"field\":\"execution_mode\",\"id\":\"compute_port.po"
    "licy.execution_mode\",\"legacy_values\":{\"dry_run\":\"dry_run\",\"offline-replay\":\"unknown\",\"real\":\"real\"},\"note\":\"A replay launches nothin"
    "g: its evidence mode is that of the replayed artifact's provenance and is unknown unless independently established.\",\"otherwise\":\"unknown\",\"sour"
    "ce_system\":\"compute_port.policy\"}],\"execution_state_rules\":[{\"execution_state\":\"pending\",\"id\":\"rph_core_v5.asset.pending\",\"legacy_status"
    "\":\"pending\",\"note\":\"Planned, nothing executed yet.\",\"source_system\":\"rph_core_v5.asset\"},{\"execution_state\":\"running\",\"id\":\"rph_core"
    "_v5.asset.running\",\"legacy_status\":\"running\",\"source_system\":\"rph_core_v5.asset\"},{\"execution_state\":\"completed\",\"id\":\"rph_core_v5.ass"
    "et.done\",\"legacy_status\":\"done\",\"note\":\"The engine finished and the declared bytes are there (rule A7). Not a validation verdict.\",\"source_s"
    "ystem\":\"rph_core_v5.asset\"},{\"execution_state\":\"failed\",\"id\":\"rph_core_v5.asset.failed\",\"legacy_status\":\"failed\",\"source_system\":\"rp"
    "h_core_v5.asset\"},{\"execution_state\":\"skipped\",\"id\":\"rph_core_v5.asset.skipped\",\"legacy_status\":\"skipped\",\"note\":\"Deliberately not run"
    " (lease busy, optional obligation).\",\"source_system\":\"rph_core_v5.asset\"},{\"execution_state\":\"unknown\",\"id\":\"rph_core_v5.asset.missing\","
    "\"legacy_status\":\"missing\",\"note\":\"A lifecycle literal of the contract that no runner in this tree writes on an asset; no execution outcome is r"
    "ecorded.\",\"source_system\":\"rph_core_v5.asset\"},{\"execution_state\":\"completed\",\"id\":\"rph_core_v5.asset.superseded\",\"legacy_status\":\"sup"
    "erseded\",\"note\":\"Only a done asset is superseded (runner._supersede_prior). Kept for provenance; not a current result.\",\"source_system\":\"rph_c"
    "ore_v5.asset\"},{\"execution_state\":\"unknown\",\"id\":\"rph_core_v5.integrity.*.execution_state\",\"legacy_status\":\"*\",\"note\":\"An integrity st"
    "atus describes files, not execution.\",\"source_system\":\"rph_core_v5.integrity\"},{\"execution_state\":\"cancelled\",\"id\":\"rph_service.command.fa"
    "iled.cancelled\",\"legacy_status\":\"failed\",\"note\":\"Cooperative cancellation reached the job.\",\"source_system\":\"rph_service.command\",\"when"
    "\":{\"equals\":\"cancelled\",\"field\":\"error.code\"}},{\"execution_state\":\"cancelled\",\"id\":\"rph_service.command.failed.interrupted\",\"legacy_"
    "status\":\"failed\",\"note\":\"A service restart stopped the command and it was not re-executed (rule C-5); not a failure of the computation.\",\"sour"
    "ce_system\":\"rph_service.command\",\"when\":{\"equals\":\"interrupted\",\"field\":\"error.code\"}},{\"execution_state\":\"pending\",\"id\":\"rph_serv"
    "ice.command.accepted\",\"legacy_status\":\"accepted\",\"note\":\"Accepted and queued (HTTP 202); not started.\",\"source_system\":\"rph_service.comman"
    "d\"},{\"execution_state\":\"running\",\"id\":\"rph_service.command.running\",\"legacy_status\":\"running\",\"source_system\":\"rph_service.command\"},"
    "{\"execution_state\":\"completed\",\"id\":\"rph_service.command.succeeded\",\"legacy_status\":\"succeeded\",\"note\":\"The command completed. `succeed"
    "ed` is the operation-log status of the command, never a statement about the science.\",\"source_system\":\"rph_service.command\"},{\"execution_state\""
    ":\"failed\",\"id\":\"rph_service.command.failed\",\"legacy_status\":\"failed\",\"source_system\":\"rph_service.command\"},{\"execution_state\":\"pendi"
    "ng\",\"id\":\"pes2ts.execution_record.queued\",\"legacy_status\":\"queued\",\"source_system\":\"pes2ts.execution_record\"},{\"execution_state\":\"runn"
    "ing\",\"id\":\"pes2ts.execution_record.running\",\"legacy_status\":\"running\",\"source_system\":\"pes2ts.execution_record\"},{\"execution_state\":\"c"
    "ompleted\",\"id\":\"pes2ts.execution_record.completed\",\"legacy_status\":\"completed\",\"source_system\":\"pes2ts.execution_record\"},{\"execution_st"
    "ate\":\"failed\",\"id\":\"pes2ts.execution_record.failed\",\"legacy_status\":\"failed\",\"source_system\":\"pes2ts.execution_record\"},{\"execution_st"
    "ate\":\"cancelled\",\"id\":\"pes2ts.execution_record.cancelled\",\"legacy_status\":\"cancelled\",\"source_system\":\"pes2ts.execution_record\"},{\"exe"
    "cution_state\":\"unknown\",\"id\":\"pes2ts.validation_result.*.execution_state\",\"legacy_status\":\"*\",\"note\":\"A ValidationResult records the val"
    "idation, not the execution; the execution state lives on the referenced ExecutionRecord.\",\"source_system\":\"pes2ts.validation_result\"},{\"executio"
    "n_state\":\"unknown\",\"id\":\"compute_port.policy.*.execution_state\",\"legacy_status\":\"*\",\"note\":\"A policy is a request, not an outcome.\",\"s"
    "ource_system\":\"compute_port.policy\"}],\"non_interchangeable\":[\"chemex_v2.verified\",\"chemex_v1.human_confirmed\",\"acp_studio.accepted\",\"litsc"
    "out.ACCEPTED\"],\"review_rules\":[{\"decision_kind\":\"none\",\"id\":\"chemex_v2.pending\",\"legacy_status\":\"pending\",\"note\":\"No human decision "
    "is recorded.\",\"source_system\":\"chemex_v2\",\"with_complete_evidence\":null,\"without_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_v"
    "erdict\":\"unreviewed\"}},{\"decision_kind\":\"final\",\"id\":\"chemex_v2.verified\",\"legacy_status\":\"verified\",\"note\":\"Produced by the human-o"
    "nly verify operation (literature.verify needs a trusted human reviewer). The literal `verified` alone is not evidence: the record must carry reviewer,"
    " time, content digest and event id.\",\"source_system\":\"chemex_v2\",\"with_complete_evidence\":{\"lifecycle_stage\":\"decided\",\"review_verdict\":"
    "\"verified\"},\"without_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"unreviewed\"}},{\"decision_kind\":\"non_final\",\"id\""
    ":\"chemex_v2.flagged\",\"legacy_status\":\"flagged\",\"note\":\"A flag records a decision tag; agents may flag through literature.patch, so it is neve"
    "r a final verdict.\",\"source_system\":\"chemex_v2\",\"with_complete_evidence\":{\"lifecycle_stage\":\"in_review\",\"review_verdict\":\"flagged\"},\"w"
    "ithout_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"unreviewed\"}},{\"decision_kind\":\"final\",\"id\":\"chemex_v2.rejected"
    "\",\"legacy_status\":\"rejected\",\"note\":\"Produced by the human-only reject operation.\",\"source_system\":\"chemex_v2\",\"with_complete_evidence\""
    ":{\"lifecycle_stage\":\"decided\",\"review_verdict\":\"rejected\"},\"without_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"u"
    "nreviewed\"}},{\"decision_kind\":\"none\",\"id\":\"chemex_v1.machine\",\"legacy_status\":\"machine\",\"note\":\"Machine extraction.\",\"source_system"
    "\":\"chemex_v1\",\"with_complete_evidence\":null,\"without_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"unreviewed\"}},{\"d"
    "ecision_kind\":\"none\",\"id\":\"chemex_v1.imported\",\"legacy_status\":\"imported\",\"note\":\"Imported from a file; not reviewed.\",\"source_system"
    "\":\"chemex_v1\",\"with_complete_evidence\":null,\"without_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"unreviewed\"}},{\"d"
    "ecision_kind\":\"none\",\"id\":\"chemex_v1.needs_review\",\"legacy_status\":\"needs_review\",\"note\":\"Review requested, no decision recorded.\",\"so"
    "urce_system\":\"chemex_v1\",\"with_complete_evidence\":null,\"without_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"unreview"
    "ed\"}},{\"decision_kind\":\"final\",\"id\":\"chemex_v1.human_confirmed\",\"legacy_status\":\"human_confirmed\",\"note\":\"Written by the DSH V1 store,"
    " a different writer and content model from V2. It is not ChemEx V2 `verified`; it maps to `verified` only through its own evidence.\",\"source_system"
    "\":\"chemex_v1\",\"with_complete_evidence\":{\"lifecycle_stage\":\"decided\",\"review_verdict\":\"verified\"},\"without_complete_evidence\":{\"lifecyc"
    "le_stage\":\"draft\",\"review_verdict\":\"unreviewed\"}},{\"decision_kind\":\"final\",\"id\":\"chemex_v1.human_rejected\",\"legacy_status\":\"human_re"
    "jected\",\"note\":\"Human rejection in the V1 store.\",\"source_system\":\"chemex_v1\",\"with_complete_evidence\":{\"lifecycle_stage\":\"decided\",\"r"
    "eview_verdict\":\"rejected\"},\"without_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"unreviewed\"}},{\"decision_kind\":\"no"
    "ne\",\"id\":\"litscout.DISCOVERED\",\"legacy_status\":\"DISCOVERED\",\"note\":\"Paper discovered, not screened.\",\"source_system\":\"litscout\",\"wit"
    "h_complete_evidence\":null,\"without_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"unreviewed\"}},{\"decision_kind\":\"none"
    "\",\"id\":\"litscout.PENDING\",\"legacy_status\":\"PENDING\",\"note\":\"Screening pending.\",\"source_system\":\"litscout\",\"with_complete_evidence\""
    ":null,\"without_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"unreviewed\"}},{\"decision_kind\":\"none\",\"id\":\"litscout.A"
    "NCHOR\",\"legacy_status\":\"ANCHOR\",\"note\":\"Anchor paper of the discovery layer; not a content review.\",\"source_system\":\"litscout\",\"with_com"
    "plete_evidence\":null,\"without_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"unreviewed\"}},{\"decision_kind\":\"none\",\"i"
    "d\":\"litscout.ACCEPTED\",\"legacy_status\":\"ACCEPTED\",\"note\":\"Paper-level screening acceptance counted toward the original-research target. It c"
    "an be assigned by a label projection (DIRECT maps to ACCEPTED) and is never a review of extracted reaction content. ACCEPTED is not verified.\",\"sour"
    "ce_system\":\"litscout\",\"with_complete_evidence\":null,\"without_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"unreviewed"
    "\"}},{\"decision_kind\":\"none\",\"id\":\"litscout.EXCLUDED\",\"legacy_status\":\"EXCLUDED\",\"note\":\"Paper excluded from the literature set; not a "
    "rejection of reviewed content.\",\"source_system\":\"litscout\",\"with_complete_evidence\":null,\"without_complete_evidence\":{\"lifecycle_stage\":\"d"
    "raft\",\"review_verdict\":\"unreviewed\"}},{\"decision_kind\":\"final\",\"id\":\"acp_studio.accepted\",\"legacy_status\":\"accepted\",\"note\":\"A bro"
    "wser-local state. It maps to `verified` only when the export carries reviewer, time, content digest and event id; the literal `accepted` is not ChemEx"
    " V2 `verified`.\",\"source_system\":\"acp_studio\",\"with_complete_evidence\":{\"lifecycle_stage\":\"decided\",\"review_verdict\":\"verified\"},\"with"
    "out_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"unreviewed\"}},{\"decision_kind\":\"non_final\",\"id\":\"acp_studio.change"
    "sRequested\",\"legacy_status\":\"changesRequested\",\"note\":\"Changes requested; a non-final decision.\",\"source_system\":\"acp_studio\",\"with_comp"
    "lete_evidence\":{\"lifecycle_stage\":\"in_review\",\"review_verdict\":\"flagged\"},\"without_complete_evidence\":{\"lifecycle_stage\":\"draft\",\"revi"
    "ew_verdict\":\"unreviewed\"}},{\"decision_kind\":\"none\",\"id\":\"rph_mechanism.machine_candidate\",\"legacy_status\":\"machine_candidate\",\"note\":"
    "\"Machine-projected mechanism.\",\"source_system\":\"rph_mechanism\",\"with_complete_evidence\":null,\"without_complete_evidence\":{\"lifecycle_stage"
    "\":\"draft\",\"review_verdict\":\"unreviewed\"}},{\"decision_kind\":\"final\",\"id\":\"rph_mechanism.human_approved\",\"legacy_status\":\"human_approv"
    "ed\",\"note\":\"May only be produced by a human command (D-013); no such command exists in this tree yet, so today the record carries no evidence.\","
    "\"source_system\":\"rph_mechanism\",\"with_complete_evidence\":{\"lifecycle_stage\":\"decided\",\"review_verdict\":\"verified\"},\"without_complete_ev"
    "idence\":{\"lifecycle_stage\":\"draft\",\"review_verdict\":\"unreviewed\"}}],\"rules\":[\"A legacy status is mapped only by a rule of its own source s"
    "ystem. No two systems share a rule, however similar the literals look.\",\"Review evidence is complete only when reviewer, reviewed_at, content_sha256"
    " and event_id are all present and well-formed.\",\"Without complete evidence a review record is lifecycle_stage=draft / review_verdict=unreviewed, wha"
    "tever its legacy status says.\",\"A legacy literal no rule covers maps fail-closed: unreviewed for review records, unknown / not_run for computation r"
    "ecords, with the note unmapped_legacy_status.\",\"execution_mode is `real` only when the legacy record literally says `real` under an explicit rule; d"
    "ry_run, skeleton, an absent mode and an unrecognized value are never upgraded.\",\"execution_state=completed never implies validation_state=passed.\"]"
    ",\"schema_version\":\"legacy-status-crosswalk.v1\",\"sources\":[{\"description\":\"ChemEx V2 / RPH-E reaction review status (`status` on a Reaction ro"
    "w).\",\"evidence_fields\":{\"content_sha256\":\"content_sha256\",\"event_id\":\"last_decision.event_id\",\"reviewed_at\":\"last_decision.at\",\"review"
    "er\":\"last_decision.actor_id\"},\"evidence_notes\":{\"content_sha256\":\"Not carried by the frozen V2 Reaction row. The exporter supplies the `rfc878"
    "5-jcs+sha-256` digest of the decided content version; the V2 ReviewEvent binds the decision to its base version through baseline_sha256. Without it th"
    "e record is unreviewed.\"},\"kind\":\"review\",\"known_statuses\":[\"pending\",\"verified\",\"flagged\",\"rejected\"],\"source_refs\":[\"RPH/rph_e/wor"
    "kspace/native_ingest.py:41\",\"RPH/rph_e/contracts/v2/schemas/model.reaction.schema.json:133\",\"RPH/rph_e/review/operations.py:266\",\"RPH/rph_e/cont"
    "racts/v2/schemas/model.review-event.schema.json:54\"],\"source_system\":\"chemex_v2\",\"source_verified\":\"read\",\"status_field\":\"status\"},{\"des"
    "cription\":\"ChemEx DSH V1 review package status (`status` on an experiment or an outcome row).\",\"evidence_fields\":{\"content_sha256\":\"content_sh"
    "a256\",\"event_id\":\"eventId\",\"reviewed_at\":\"createdAt\",\"reviewer\":\"actorId\"},\"evidence_notes\":{\"content_sha256\":\"V1 carries no content"
    " digest; the exporter supplies the digest of the confirmed content version. Without it the record is unreviewed.\",\"reviewer\":\"Taken from the V1 Re"
    "viewEvent that decided the target; an event whose actor is not `human` is not human evidence.\"},\"human_guard\":{\"equals\":\"human\",\"field\":\"act"
    "or\"},\"kind\":\"review\",\"known_statuses\":[\"machine\",\"imported\",\"needs_review\",\"human_confirmed\",\"human_rejected\"],\"source_refs\":[\"dsh"
    "-plugin-chemdata/contracts/review-package.schema.json:133\",\"dsh-plugin-chemdata/contracts/review-package.schema.json:160\",\"dsh-plugin-chemdata/con"
    "tracts/review-event.schema.json:30\"],\"source_system\":\"chemex_v1\",\"source_verified\":\"read\",\"status_field\":\"status\"},{\"description\":\"Lit"
    "Scout paper screening state (`status` on a papers row). It classifies a PAPER for the discovery layer; it is not a review of extracted reaction conten"
    "t.\",\"evidence_fields\":{\"content_sha256\":null,\"event_id\":null,\"reviewed_at\":null,\"reviewer\":null},\"evidence_notes\":{\"reviewer\":\"The scr"
    "eening state carries no reviewer identity, time stamp, content digest or event id. Every LitScout state therefore maps to unreviewed.\"},\"kind\":\"re"
    "view\",\"known_statuses\":[\"DISCOVERED\",\"PENDING\",\"ANCHOR\",\"ACCEPTED\",\"EXCLUDED\"],\"source_refs\":[\"lit-scout/scripts/db.py:90\",\"lit-scou"
    "t/scripts/db.py:91\"],\"source_system\":\"litscout\",\"source_verified\":\"read\",\"status_field\":\"status\"},{\"description\":\"ACP Studio IndexedDB"
    " asset review state (browser-local store acp-studio-assets-v1).\",\"evidence_fields\":{\"content_sha256\":\"content_sha256\",\"event_id\":\"event_id\""
    ",\"reviewed_at\":\"reviewed_at\",\"reviewer\":\"reviewer\"},\"evidence_notes\":{\"reviewer\":\"Adapter-supplied under the canonical slot names. The St"
    "udio carrier field names and the status field were NOT read in this checkout (the Studio source tree is not available here); the literals come from th"
    "e T00 writer registry.\"},\"kind\":\"review\",\"known_statuses\":[\"accepted\",\"changesRequested\"],\"source_refs\":[\"research/audits/acp-v3-t00-202"
    "61209/WRITER_REGISTRY.yaml:204\"],\"source_system\":\"acp_studio\",\"source_verified\":\"cited_only\",\"status_field\":null},{\"description\":\"RPH-P "
    "mechanism review status (`mechanism_review_status` of a projected reaction graph).\",\"evidence_fields\":{\"content_sha256\":\"content_sha256\",\"even"
    "t_id\":\"event_id\",\"reviewed_at\":\"reviewed_at\",\"reviewer\":\"reviewer\"},\"evidence_notes\":{\"reviewer\":\"Adapter-supplied: no command in this"
    " tree produces human_approved (decision D-013), so no native evidence carrier exists yet.\"},\"kind\":\"review\",\"known_statuses\":[\"machine_candida"
    "te\",\"human_approved\"],\"source_refs\":[\"RPH/rph_core/v5/mechanism/minimal/models.py:125\",\"RPH/rph_service/projections.py:685\"],\"source_system"
    "\":\"rph_mechanism\",\"source_verified\":\"read\",\"status_field\":\"mechanism_review_status\"},{\"description\":\"RPH-C computation asset entry (`sta"
    "tus` lifecycle status, `execution_mode`).\",\"kind\":\"computation\",\"known_statuses\":[\"pending\",\"running\",\"done\",\"failed\",\"missing\",\"sup"
    "erseded\",\"skipped\"],\"source_refs\":[\"RPH/rph_core/v5/contracts.py:152\",\"RPH/rph_core/v5/contracts.py:181\",\"RPH/rph_core/v5/contracts.py:183\""
    ",\"RPH/rph_core/v5/planning/runner.py:511\"],\"source_system\":\"rph_core_v5.asset\",\"source_verified\":\"read\",\"status_field\":\"status\"},{\"desc"
    "ription\":\"RPH-C integrity status of one asset entry in integrity_report.v1 (rule A7: files present and hash-matching, normal termination).\",\"kind"
    "\":\"computation\",\"known_statuses\":[\"verified\",\"failed\",\"legacy_unverified\",\"not_real\"],\"source_refs\":[\"RPH/rph_core/v5/planning/integri"
    "ty.py:57\"],\"source_system\":\"rph_core_v5.integrity\",\"source_verified\":\"read\",\"status_field\":\"status\"},{\"description\":\"RPH Service opera"
    "tion-log status of a command.\",\"kind\":\"computation\",\"known_statuses\":[\"accepted\",\"running\",\"succeeded\",\"failed\"],\"source_refs\":[\"RPH"
    "/rph_service/application.py:63\",\"RPH/rph_service/application.py:62\",\"RPH/rph_service/errors.py:37\"],\"source_system\":\"rph_service.command\",\"s"
    "ource_verified\":\"read\",\"status_field\":\"status\"},{\"description\":\"PES2TS ExecutionRecord status.\",\"kind\":\"computation\",\"known_statuses\""
    ":[\"queued\",\"running\",\"completed\",\"failed\",\"cancelled\"],\"source_refs\":[\"PES2TS/pes2ts_core/contracts/core.py:27\"],\"source_system\":\"pes"
    "2ts.execution_record\",\"source_verified\":\"read\",\"status_field\":\"status\"},{\"description\":\"PES2TS ValidationResult status (the source of the "
    "canonical validation_state values).\",\"kind\":\"computation\",\"known_statuses\":[\"not_run\",\"incomplete\",\"passed\",\"failed\"],\"source_refs\":["
    "\"PES2TS/pes2ts_core/contracts/core.py:30\"],\"source_system\":\"pes2ts.validation_result\",\"source_verified\":\"read\",\"status_field\":\"status\"},"
    "{\"description\":\"Requested execution mode of a ComputePort request (execution_policy.execution_mode of a ComputeSpec).\",\"kind\":\"computation\",\""
    "known_statuses\":[],\"source_refs\":[\"research/audits/acp-v3-t00-20261209/COMPUTE_PORT_MAPPING.md:114\"],\"source_system\":\"compute_port.policy\",\""
    "source_verified\":\"read\",\"status_field\":null}],\"validation_state_rules\":[{\"id\":\"rph_core_v5.asset.*.validation_state\",\"legacy_status\":\"*"
    "\",\"note\":\"A lifecycle status carries no validation verdict.\",\"source_system\":\"rph_core_v5.asset\",\"validation_state\":\"not_run\"},{\"id\":\""
    "rph_core_v5.integrity.verified\",\"legacy_status\":\"verified\",\"note\":\"Every declared file exists and matches its SHA-256 and the engine terminate"
    "d normally: necessary, not sufficient, for a scientific validation.\",\"source_system\":\"rph_core_v5.integrity\",\"validation_state\":\"incomplete\"}"
    ",{\"id\":\"rph_core_v5.integrity.failed\",\"legacy_status\":\"failed\",\"note\":\"A missing file, hash mismatch or abnormal termination fails any vali"
    "dation.\",\"source_system\":\"rph_core_v5.integrity\",\"validation_state\":\"failed\"},{\"id\":\"rph_core_v5.integrity.legacy_unverified\",\"legacy_st"
    "atus\":\"legacy_unverified\",\"source_system\":\"rph_core_v5.integrity\",\"validation_state\":\"not_run\"},{\"id\":\"rph_core_v5.integrity.not_real\","
    "\"legacy_status\":\"not_real\",\"source_system\":\"rph_core_v5.integrity\",\"validation_state\":\"not_run\"},{\"id\":\"rph_service.command.*.validatio"
    "n_state\",\"legacy_status\":\"*\",\"note\":\"A command status says whether the command ran, not whether its result is valid.\",\"source_system\":\"rph"
    "_service.command\",\"validation_state\":\"not_run\"},{\"id\":\"pes2ts.execution_record.*.validation_state\",\"legacy_status\":\"*\",\"source_system\":"
    "\"pes2ts.execution_record\",\"validation_state\":\"not_run\"},{\"id\":\"pes2ts.validation_result.not_run\",\"legacy_status\":\"not_run\",\"source_syst"
    "em\":\"pes2ts.validation_result\",\"validation_state\":\"not_run\"},{\"id\":\"pes2ts.validation_result.incomplete\",\"legacy_status\":\"incomplete\","
    "\"source_system\":\"pes2ts.validation_result\",\"validation_state\":\"incomplete\"},{\"id\":\"pes2ts.validation_result.passed\",\"legacy_status\":\"pa"
    "ssed\",\"source_system\":\"pes2ts.validation_result\",\"validation_state\":\"passed\"},{\"id\":\"pes2ts.validation_result.failed\",\"legacy_status\":"
    "\"failed\",\"source_system\":\"pes2ts.validation_result\",\"validation_state\":\"failed\"},{\"id\":\"compute_port.policy.*.validation_state\",\"legacy"
    "_status\":\"*\",\"source_system\":\"compute_port.policy\",\"validation_state\":\"not_run\"}]}"
)
CROSSWALK: _t.Final[dict[str, _t.Any]] = _json.loads(CROSSWALK_JSON)
