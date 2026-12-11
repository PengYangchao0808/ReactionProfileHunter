"""RPH local service (R4-1): the only process that writes research data.

The package is deliberately importable **without** an HTTP framework: this module
only carries the version.  ``rph_service.api`` is the only module allowed to
import FastAPI/Starlette (same discipline as RPH-E, decision D-009).

Rule C entry points (plan section 4):

* :func:`rph_service.application.execute_command` -- the single write entry;
* :mod:`rph_service.jobs` -- asynchronous execution of the accepted long
  commands (worker threads, ``job.progress`` events, cooperative cancellation,
  rule-C-5 restart recovery, the three resource limits);
* :mod:`rph_service.ingest` -- the ingest saga of section 10.6
  (``prepared -> verified -> publishing -> published`` / ``compensated``,
  content-addressed publication, startup resume/expiry);
* :mod:`rph_service.write_guard` -- compatibility forwarder to the rule-C-3
  guard, whose implementation lives in :mod:`rph_core.utils.write_guard` so the
  four domain CLIs do not import this package; :mod:`rph_service.config`
  re-exports the shared ``service.lock`` primitives;
* :mod:`rph_service.queries` / :mod:`rph_service.runs` -- read-only projections;
* :mod:`rph_service.projections` -- read-only reaction -> run artifact projections
  of the ACP second layer (mechanism / structures / fields / descriptors /
  attribution / energy-profile, R4-1d);
* :mod:`rph_service.literature` -- read-only RPH-E literature projections
  (papers / reactions / literature graph / PDF pages / assets, R4-1d);
* :mod:`rph_service.events` -- versioned events + SSE stream.

ComputePort v1 (runbook T06): :mod:`rph_service.compute_port` and
:mod:`rph_service.compute_cli` -- the six compute commands (capabilities,
status, collect, submit, resume, cancel) in one envelope with exit classes
0-5; offline replay / dry run only, one statically routed provider and
request identity on top of the operation log.
"""

from __future__ import annotations

__all__ = ["SERVICE_NAME", "SERVICE_VERSION", "__version__"]

SERVICE_NAME = "rph_service"
SERVICE_VERSION = "0.4.0"
__version__ = SERVICE_VERSION
