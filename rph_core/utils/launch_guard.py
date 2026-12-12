"""Launch permits -- the RPH compute brake.

Every code path in this repository that starts an external program (ORCA,
Gaussian, xTB, CREST, Shermo, Multiwfn, ISOSTAT, ...) must first call
:func:`require_launch_permit`.  Guarding ``subprocess`` itself is not the point:
the point is that no external process may be started unless a permit minted by
the trusted compute entry point is active.

Permit lifecycle (design: ``RPH_ACP_Detailed_Design_2026-12-05`` sections 1.7,
11.1, 14.6; acceptance negative case D-5):

* :func:`mint_qc_permit` -- context manager used only by
  :meth:`rph_core.v5.planning.executor.RealExecutor.execute` while it really
  dispatches an obligation.
* :func:`mint_postprocess_permit` -- context manager reserved for the future
  field-generation writers (it is defined here so that the signing API exists,
  but nothing mints it in round 2).
* Both minters are defined in **this module only**.  The active permits travel
  in a :mod:`contextvars` context variable, so they follow the call stack and
  are cleared automatically when the minting block exits (also on errors).

There is deliberately **no** environment-variable hook, global switch, "test
mode", or empty-site wildcard: an absent permit always means
:class:`LaunchForbidden`.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TypedDict

#: Permit kinds from the design document.  ``qc`` covers actual quantum
#: chemistry jobs; ``postprocess`` covers derived field/wavefunction tools.
QC = "qc"
POSTPROCESS = "postprocess"
LAUNCH_KINDS: tuple[str, str] = (QC, POSTPROCESS)


class LaunchForbidden(RuntimeError):
    """Raised when an external program launch is attempted without a permit.

    Deliberately a :class:`RuntimeError` (not :class:`OSError`): several runner
    modules catch ``OSError``/``FileNotFoundError`` around their subprocess call
    to degrade gracefully; a forbidden launch must never be swallowed there.
    """


class LaunchPermit(TypedDict):
    """The signed permit that authorizes one external launch (design section 11.1)."""

    kind: str
    site: str
    run_id: str
    obligation_id: str
    job_key: str
    attempt: int
    execution_mode: str


#: Every real external-program launch site of design document section 1.7.
#: ``site`` strings are stable identifiers: ``<module dotted path>.<qualname>``
#: with the module path relative to ``rph_core`` (or to the repository root for
#: entry-point scripts).
#:
#: ``tests/test_launch_guard.py`` statically asserts that every entry below
#: calls :func:`require_launch_permit` before its ``subprocess`` call, and that
#: the RPH source tree contains no un-registered ``subprocess`` call site.
EXPECTED_LAUNCH_SITES: dict[str, str] = {
    # -- QC compute: qc permits are minted only by RealExecutor.execute ----
    "utils.orca_interface.ORCAInterface._execute_orca_process": QC,
    "utils.orca_interface.ORCAInterface._run_orca_no_timeout": QC,
    "utils.qc_interface.GaussianRunner.run": QC,
    "utils.qc_interface.CRESTInterface.run_conformer_search": QC,
    "utils.qc_interface.CRESTInterface.run_batch_optimization": QC,
    "utils.qc_interface.try_formchk": QC,
    "utils.qc_interface.GaussianInterface.optimize": QC,
    "utils.qc_interface.GaussianInterface.constrained_optimize": QC,
    "utils.xtb_runner.XTBRunner.optimize": QC,
    "utils.xtb_runner.XTBRunner._run_command": QC,
    "utils.xtb_runner.XTBRunner.single_point": QC,
    "steps.conformer_search.xtb_thermo.run_xtb_enso": QC,
    # -- V5.1 compute chain merged from main (L4 generation/refinement) ------
    "utils.qc_interface.CRESTInterface.run_conformer_ensemble": QC,
    "utils.qc_jobs.run_crest_ensemble": QC,
    "utils.avgflow_interface.generate_raw_ensemble": QC,
    "utils.gsm_interface._run_process": QC,
    # -- Post-processing tools: postprocess permits (round 3 field writers) --
    "utils.multiwfn_runner.MultiwfnRunner._get_multiwfn_version": POSTPROCESS,
    "utils.multiwfn_runner.MultiwfnRunner._run_multiwfn_script": POSTPROCESS,
    "utils.isostat_runner.run_isostat": POSTPROCESS,
    "utils.thermo.shermo.run_shermo_record": POSTPROCESS,
}

#: Site identifiers that a QC permit may be minted for.
QC_LAUNCH_SITES: tuple[str, ...] = tuple(
    site for site, kind in EXPECTED_LAUNCH_SITES.items() if kind == QC
)
#: Site identifiers that a postprocess permit may be minted for.
POSTPROCESS_LAUNCH_SITES: tuple[str, ...] = tuple(
    site for site, kind in EXPECTED_LAUNCH_SITES.items() if kind == POSTPROCESS
)

#: Fields accepted by ``mint_*_permit`` besides the implicitly fixed ``kind``.
_PERMIT_FIELDS: tuple[str, ...] = (
    "site",
    "run_id",
    "obligation_id",
    "job_key",
    "attempt",
    "execution_mode",
)

#: Active permits for the current context.  A tuple is used (instead of a single
#: permit) because one real V5 obligation can fan out to several launch sites,
#: e.g. a constrained TS pre-optimisation followed by the optimised TS job.
_ACTIVE_PERMITS: contextvars.ContextVar[tuple[LaunchPermit, ...]] = contextvars.ContextVar(
    "rph_active_launch_permits", default=()
)


def _validate_site(site: object, kind: str) -> str:
    """Return *site* when it is a registered launch site for *kind*."""

    if not isinstance(site, str) or not site.strip():
        raise ValueError("launch site must be a non-empty registered site identifier")
    registered_kind = EXPECTED_LAUNCH_SITES.get(site)
    if registered_kind is None:
        raise ValueError(f"unregistered launch site: {site!r}")
    if registered_kind != kind:
        raise ValueError(
            f"launch site {site!r} is registered as {registered_kind!r}; "
            f"it cannot hold a {kind!r} permit"
        )
    return site


def _make_permit(kind: str, fields: dict[str, object]) -> LaunchPermit:
    """Validate the caller fields and build the immutable-by-convention permit."""

    if kind not in LAUNCH_KINDS:
        raise ValueError(f"unknown launch kind {kind!r}; expected one of {LAUNCH_KINDS}")
    expected = set(_PERMIT_FIELDS)
    provided = set(fields)
    if provided != expected:
        missing = sorted(expected - provided)
        extra = sorted(provided - expected)
        raise TypeError(
            f"mint_{kind}_permit() accepts exactly {sorted(expected)}; "
            f"missing={missing}, extra={extra}"
        )
    site = _validate_site(fields["site"], kind)
    for name in ("run_id", "obligation_id", "job_key"):
        value = fields[name]
        if not isinstance(value, str):
            raise TypeError(f"launch permit field {name!r} must be a string")
    attempt = fields["attempt"]
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise ValueError("launch permit field 'attempt' must be a positive integer")
    execution_mode = fields["execution_mode"]
    if not isinstance(execution_mode, str) or not execution_mode.strip():
        raise ValueError("launch permit field 'execution_mode' must be a non-empty string")
    return LaunchPermit(
        kind=kind,
        site=site,
        run_id=str(fields["run_id"]),
        obligation_id=str(fields["obligation_id"]),
        job_key=str(fields["job_key"]),
        attempt=attempt,
        execution_mode=execution_mode,
    )


def require_launch_permit(site: str, kind: str) -> LaunchPermit:
    """Return the active permit for *site*/*kind* or raise :class:`LaunchForbidden`.

    Missing permit, permit-kind mismatch and permit-site mismatch are all
    hard failures.  This function is the only way for launch sites to obtain a
    permit; it never reads the environment or a global switch.
    """

    if kind not in LAUNCH_KINDS:
        raise ValueError(f"unknown launch kind {kind!r}; expected one of {LAUNCH_KINDS}")
    if not isinstance(site, str) or not site.strip():
        raise ValueError("launch site must be a non-empty string")

    active = _ACTIVE_PERMITS.get()
    for permit in reversed(active):
        if permit["site"] != site:
            continue
        if permit["kind"] != kind:
            raise LaunchForbidden(
                f"active launch permit for site {site!r} is {permit['kind']!r}, "
                f"{kind!r} launch is forbidden"
            )
        return LaunchPermit(**permit)
    if not active:
        raise LaunchForbidden(
            f"no launch permit is active: {kind} launch at {site!r} is forbidden"
        )
    raise LaunchForbidden(
        f"active launch permits do not cover {kind} launch at site {site!r} "
        f"(active sites: {[permit['site'] for permit in active]})"
    )


def active_launch_permits() -> tuple[LaunchPermit, ...]:
    """Return the permits active in the current context (read-only inspection).

    Intended for tests and audit logging; launch sites must use
    :func:`require_launch_permit` instead.
    """

    return tuple(LaunchPermit(**permit) for permit in _ACTIVE_PERMITS.get())


@contextmanager
def mint_qc_permit(**fields: object) -> Iterator[LaunchPermit]:
    """Mint one ``qc`` permit for the duration of the ``with`` block.

    Only :meth:`rph_core.v5.planning.executor.RealExecutor.execute` may mint a
    ``qc`` permit (the signing site is enforced by
    ``tests/test_launch_guard.py``), and only while it is really dispatching an
    obligation -- never on dry-run, skeleton or reuse paths.
    """

    permit = _make_permit(QC, dict(fields))
    token = _ACTIVE_PERMITS.set(_ACTIVE_PERMITS.get() + (permit,))
    try:
        yield permit
    finally:
        _ACTIVE_PERMITS.reset(token)


@contextmanager
def mint_postprocess_permit(**fields: object) -> Iterator[LaunchPermit]:
    """Mint one ``postprocess`` permit for the duration of the ``with`` block.

    Reserved for the field-generation writers of round 3; nothing mints a
    postprocess permit in round 2.
    """

    permit = _make_permit(POSTPROCESS, dict(fields))
    token = _ACTIVE_PERMITS.set(_ACTIVE_PERMITS.get() + (permit,))
    try:
        yield permit
    finally:
        _ACTIVE_PERMITS.reset(token)


__all__ = [
    "EXPECTED_LAUNCH_SITES",
    "LAUNCH_KINDS",
    "LaunchForbidden",
    "LaunchPermit",
    "POSTPROCESS",
    "POSTPROCESS_LAUNCH_SITES",
    "QC",
    "QC_LAUNCH_SITES",
    "active_launch_permits",
    "mint_postprocess_permit",
    "mint_qc_permit",
    "require_launch_permit",
]
