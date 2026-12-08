"""GPU job orchestration for the V5 L4 AvgFlow generation step.

The heavy lifting lives behind the subprocess boundary in
:mod:`rph_core.utils.avgflow_interface`; this module only validates the job
payload and turns a failed boundary call into a typed error for the executor.
It deliberately carries no ORCA/xTB logic.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping

logger = logging.getLogger(__name__)

__all__ = ["GenerationError", "run_avgflow_generation"]


class GenerationError(RuntimeError):
    """The GPU generation job could not produce a usable raw seed bank."""

    def __init__(
        self,
        message: str,
        *,
        failure_type: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.failure_type = failure_type
        self.extra = dict(extra or {})


def run_avgflow_generation(
    *,
    species: Mapping[str, Any],
    obligation: Mapping[str, Any],
    options: Mapping[str, Any],
    directory: Path,
    config: Mapping[str, Any],
) -> dict[str, Any]:
    """Run one ``conformer_generate`` obligation and return its payload."""

    from rph_core.utils import qc_jobs  # local import: keep the GPU path optional

    result = qc_jobs.run_conformer_generate(
        species=species,
        obligation=obligation,
        options=options,
        directory=Path(directory),
        config=dict(config),
    )
    if result.status != "complete":
        raise GenerationError(
            result.error or "AvgFlow generation failed",
            failure_type=result.failure_type,
            extra=dict(result.extra or {}),
        )
    payload = dict(result.extra or {})
    raw_xyz = Path(str(payload.get("raw_xyz") or ""))
    manifest = Path(str(payload.get("generation_manifest") or ""))
    if not raw_xyz.is_file():
        raise GenerationError(f"AvgFlow reported success but wrote no raw.xyz: {raw_xyz}")
    if not manifest.is_file():
        raise GenerationError(
            f"AvgFlow reported success but wrote no generation_manifest.json: {manifest}"
        )
    payload["raw_xyz"] = str(raw_xyz)
    payload["generation_manifest"] = str(manifest)
    payload.setdefault("n_frames", 0)
    payload.setdefault("evidence", {})
    logger.info(
        "conformer_generate produced %s frames in %s (reused=%s)",
        payload.get("n_frames"),
        directory,
        payload.get("reused"),
    )
    return payload
