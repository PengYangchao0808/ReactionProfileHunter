"""Asynchronous command execution for the RPH local service (R4-1b).

Section 10.5 of the design makes every long operation asynchronous: the command
is *accepted* in one short transaction, then runs on a worker thread while
progress is published as ``job.progress`` events over the same SSE log.  This
module owns that worker layer; the single write entry
(:func:`rph_service.application.execute_command`) still performs the accept
transaction, the idempotency/revision checks and the final
``command.succeeded`` / ``command.failed`` publication.

Discipline (rules C2/C4/C5):

* the worker never holds an SQLite transaction while the computation runs -- the
  accept commit happens before submission and the result commit happens after
  the handler returns (negative case C-4);
* **no new compute entry point**: the job runners in :mod:`rph_service.commands`
  only call the stable V5 / F / ML public APIs through their lazy module
  imports.  Real QC dispatch keeps going through
  ``rph_core.v5.planning.executor.RealExecutor`` and its launch permits;
* cancellation is cooperative: ``qc.cancel`` writes a request (memory event +
  ``job_cancellations`` row), the runner checks it between obligations and lets
  the in-flight obligation finish (the runner/lease semantics own the job);
* restart safety (negative case C-5): :func:`recover` runs when a new process
  takes the data-root lock.  Commands that were ``accepted``/``running`` when
  the previous process died are recorded ``failed`` with the ``interrupted``
  code and are **never re-executed**; resubmitting the same command id /
  idempotency key replays that outcome instead of recomputing.  Attempt
  directories (``work/jobs/<obligation_id>/attempt-<n>/``, R3-4) keep the
  outputs of the interrupted attempt intact for the next run.

The three simple upper bounds of plan section 10.2 are enforced at admission
(time-of-submit) for the job count and core count and cooperatively between
obligations for the wall-clock budget; exceeding one is a ``resource_limit``
error -- there is no approval system.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Mapping

from rph_service import events as events_module
from rph_service.errors import CommandError, resource_limit
from rph_service.util import to_iso, utc_now

if TYPE_CHECKING:  # pragma: no cover - typing only (avoids an import cycle)
    from rph_service.application import CommandRequest, ServiceRuntime
    from rph_service.commands import CommandSpec
    from rph_service.identity import Actor

__all__ = [
    "AsyncJob",
    "COMPUTE_LANE",
    "CONTROL_LANE",
    "JOB_PROGRESS_EVENT",
    "JobContext",
    "JobManager",
    "recover",
]

logger = logging.getLogger(__name__)

COMPUTE_LANE = "compute"
CONTROL_LANE = "control"
JOB_PROGRESS_EVENT = "job.progress"

#: A graceful shutdown waits this long for cooperative workers (a real ORCA job
#: cannot be killed from here; the next start recovers it as interrupted).
_JOIN_TIMEOUT_SECONDS = 5.0


# --------------------------------------------------------------------------
# job records
# --------------------------------------------------------------------------


@dataclass
class AsyncJob:
    """One accepted asynchronous command, owned by a worker thread."""

    job_id: str
    run_id: str
    command: "CommandRequest"
    spec: "CommandSpec"
    actor: "Actor"
    lane: str
    cores: int
    revision_after: int
    on_success: Callable[["AsyncJob", dict[str, Any]], Any]
    on_failure: Callable[["AsyncJob", CommandError], None]
    cancel_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    started_monotonic: float = 0.0

    @property
    def command_type(self) -> str:
        return str(self.command.command_type)


@dataclass
class JobContext:
    """The object a job runner receives: runtime + progress + cancellation."""

    manager: "JobManager"
    job: AsyncJob
    runtime: "ServiceRuntime"

    # -- convenience -------------------------------------------------------
    @property
    def command(self) -> "CommandRequest":
        return self.job.command

    @property
    def actor(self) -> "Actor":
        return self.job.actor

    @property
    def job_id(self) -> str:
        return self.job.job_id

    @property
    def run_id(self) -> str:
        return self.job.run_id

    @property
    def command_type(self) -> str:
        return self.job.command_type

    @property
    def execution_mode(self) -> str:
        return str(self.command.execution_mode)

    # -- progress / control ------------------------------------------------
    def emit_progress(self, **payload: Any) -> int | None:
        """Append one ``job.progress`` event (best effort, never fatal)."""

        return self.manager.emit_progress(self.job, payload)

    def cancel_requested(self) -> bool:
        """True when a cooperative cancellation request targets this job."""

        return self.manager.cancellation_requested(self.job)

    def elapsed_seconds(self) -> float:
        return max(0.0, self.manager.clock() - self.job.started_monotonic)

    def check_runtime_budget(self) -> None:
        """Raise ``resource_limit`` when the configured runtime cap is exceeded."""

        limit = int(self.runtime.config.max_runtime_seconds)
        elapsed = self.elapsed_seconds()
        if elapsed > limit:
            raise resource_limit(
                f"the job exceeded the configured runtime limit of {limit}s; the remaining "
                "obligations were not dispatched (plan section 10.2 resource limit)",
                limit="max_runtime_seconds",
                configured=limit,
                elapsed_seconds=round(elapsed, 3),
                job_id=self.job_id,
            )


# --------------------------------------------------------------------------
# manager
# --------------------------------------------------------------------------


class JobManager:
    """Thread fan-out for accepted commands with admission control and recovery.

    One instance belongs to a :class:`~rph_service.application.ServiceRuntime`.
    ``compute`` jobs are bounded by the configured worker/cores limits; the
    ``control`` lane (``qc.cancel``) runs immediately so a control command can
    never queue behind the very job it is cancelling.
    """

    def __init__(self, runtime: "ServiceRuntime", *, clock: Callable[[], float] = time.monotonic) -> None:
        self.runtime = runtime
        self.clock = clock
        self._lock = threading.RLock()
        self._active: dict[str, AsyncJob] = {}
        self._closing = False

    # -- admission ---------------------------------------------------------
    def _admission_check(self, spec: "CommandSpec", cores: int) -> None:
        config = self.runtime.config
        with self._lock:
            if self._closing:
                raise resource_limit(
                    "the service is shutting down and no longer accepts jobs",
                    limit="service_lifecycle",
                )
            if spec.lane != COMPUTE_LANE:
                return
            compute_jobs = [job for job in self._active.values() if job.lane == COMPUTE_LANE]
            if len(compute_jobs) >= int(config.max_workers):
                raise resource_limit(
                    f"the service already runs {len(compute_jobs)} compute job(s); the configured "
                    f"maximum is {config.max_workers}",
                    limit="max_workers",
                    configured=int(config.max_workers),
                    active=len(compute_jobs),
                )
            requested = max(1, int(cores))
            active_cores = sum(job.cores for job in compute_jobs)
            if requested > int(config.max_cores) or active_cores + requested > int(config.max_cores):
                raise resource_limit(
                    f"the job requests {requested} core(s); {active_cores} are already in use and "
                    f"the configured maximum is {config.max_cores}",
                    limit="max_cores",
                    configured=int(config.max_cores),
                    requested=requested,
                    active=active_cores,
                )

    def submit(
        self,
        command: "CommandRequest",
        spec: "CommandSpec",
        actor: "Actor",
        *,
        revision_after: int,
        on_success: Callable[[AsyncJob, dict[str, Any]], Any],
        on_failure: Callable[[AsyncJob, CommandError], None],
        cores: int = 1,
    ) -> AsyncJob:
        """Admit and start one asynchronous command; returns the job record."""

        if spec.job_runner is None:  # pragma: no cover - registry invariant
            raise CommandError(
                "internal_error", f"async command '{spec.command_type}' has no job runner"
            )
        job = AsyncJob(
            job_id=str(command.command_id),
            run_id=str(command.aggregate_id),
            command=command,
            spec=spec,
            actor=actor,
            lane=str(spec.lane),
            cores=max(1, int(cores)),
            revision_after=int(revision_after),
            on_success=on_success,
            on_failure=on_failure,
        )
        self._admission_check(spec, job.cores)
        job.started_monotonic = self.clock()
        thread = threading.Thread(
            target=self._run,
            args=(job,),
            name=f"rph-job-{job.job_id[:16]}",
            daemon=True,
        )
        job.thread = thread
        with self._lock:
            self._active[job.job_id] = job
        thread.start()
        return job

    # -- worker ------------------------------------------------------------
    def _run(self, job: AsyncJob) -> None:
        try:
            self._mark_running(job)
            context = JobContext(manager=self, job=job, runtime=self.runtime)
            try:
                raw_result = job.spec.job_runner(context, dict(job.command.payload))
                if raw_result is None:
                    raw_result = {}
                if not isinstance(raw_result, Mapping):
                    raise CommandError(
                        "internal_error", "asynchronous job returned a non-object result"
                    )
                job.on_success(job, dict(raw_result))
            except BaseException as error:  # noqa: BLE001 - always publish a failure
                mapped = _map_job_error(error)
                logger.warning(
                    "async command %s (%s) failed: %s: %s",
                    job.job_id,
                    job.command_type,
                    mapped.code,
                    mapped.message,
                )
                try:
                    job.on_failure(job, mapped)
                except Exception:  # pragma: no cover - never mask the failure
                    logger.exception("failed to publish the async command failure")
        except BaseException:  # pragma: no cover - defensive boundary
            logger.exception("asynchronous job %s crashed before its outcome was published", job.job_id)
        finally:
            with self._lock:
                self._active.pop(job.job_id, None)
            try:
                self._discard_cancellation(job.job_id)
            except Exception:  # pragma: no cover - database may be closing
                logger.debug("could not clear the cancellation row for %s", job.job_id, exc_info=True)

    def _mark_running(self, job: AsyncJob) -> None:
        """Flip the operation to ``running`` and publish the first progress event."""

        try:
            with self.runtime.db.transaction() as conn:
                self.runtime.db.mark_operation_running(conn, job.job_id)
                event = events_module.append_event(
                    conn,
                    stream=_job_stream(job),
                    aggregate_type=job.command.aggregate_type,
                    aggregate_id=job.command.aggregate_id,
                    event_type=JOB_PROGRESS_EVENT,
                    command_id=job.job_id,
                    actor_id=job.actor.actor_id,
                    actor_kind=job.actor.kind,
                    payload={
                        "stage": "running",
                        "command_type": job.command_type,
                        "run_id": job.run_id,
                        "lane": job.lane,
                    },
                )
            self.runtime.bus.publish(event.seq)
        except Exception:  # pragma: no cover - progress is best effort
            logger.warning("could not mark async command %s running", job.job_id, exc_info=True)

    # -- progress ----------------------------------------------------------
    def emit_progress(self, job: AsyncJob, payload: Mapping[str, Any]) -> int | None:
        """Persist one ``job.progress`` event; a failure never aborts the job."""

        body = {
            "command_id": job.job_id,
            "command_type": job.command_type,
            "run_id": job.run_id,
            "execution_mode": str(job.command.execution_mode),
        }
        body.update({str(key): value for key, value in payload.items()})
        try:
            with self.runtime.db.transaction() as conn:
                event = events_module.append_event(
                    conn,
                    stream=_job_stream(job),
                    aggregate_type=job.command.aggregate_type,
                    aggregate_id=job.command.aggregate_id,
                    event_type=JOB_PROGRESS_EVENT,
                    command_id=job.job_id,
                    actor_id=job.actor.actor_id,
                    actor_kind=job.actor.kind,
                    payload=body,
                )
            self.runtime.bus.publish(event.seq)
            return event.seq
        except Exception:  # pragma: no cover - progress is best effort
            logger.warning("could not publish progress for %s", job.job_id, exc_info=True)
            return None

    # -- cancellation ------------------------------------------------------
    def request_cancel(self, command_id: str, *, persist: bool = True) -> bool:
        """Request cooperative cancellation of one job.

        The in-memory event wakes a worker that is already running; the database
        row covers the (single-process) request even if the worker only looks at
        the persisted state.  A request never kills a subprocess.
        """

        with self._lock:
            job = self._active.get(str(command_id))
        if job is not None:
            job.cancel_event.set()
        persisted = False
        if persist:
            try:
                with self.runtime.db.transaction() as conn:
                    self.runtime.db.put_cancellation(
                        conn,
                        command_id=str(command_id),
                        run_id=(job.run_id if job is not None else ""),
                        actor_id=(job.actor.actor_id if job is not None else "system"),
                    )
                persisted = True
            except Exception:  # pragma: no cover - database may be closing
                logger.warning("could not persist the cancellation request for %s", command_id, exc_info=True)
        return job is not None or persisted

    def cancellation_requested(self, job: AsyncJob) -> bool:
        if job.cancel_event.is_set():
            return True
        try:
            row = self.runtime.db.get_cancellation(job.job_id)
        except Exception:  # pragma: no cover - database may be closing
            return False
        if row is not None:
            job.cancel_event.set()
            return True
        return False

    def _discard_cancellation(self, command_id: str) -> None:
        with self.runtime.db.transaction() as conn:
            self.runtime.db.delete_cancellation(conn, command_id)

    # -- introspection / lifecycle ----------------------------------------
    def active_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = list(self._active.values())
        return [
            {
                "job_id": job.job_id,
                "command_type": job.command_type,
                "run_id": job.run_id,
                "lane": job.lane,
                "cores": job.cores,
                "elapsed_seconds": round(max(0.0, self.clock() - job.started_monotonic), 3),
            }
            for job in jobs
        ]

    def active_count(self) -> int:
        with self._lock:
            return len(self._active)

    def close(self) -> None:
        """Stop accepting jobs, signal cancellation and join briefly.

        A real QC subprocess cannot be killed from here (rule: cancellation is
        cooperative and the runner/lease owns the job), so a job that is still
        running after the join timeout is left to the process exit; its operation
        row stays ``running`` and the next startup recovers it as ``interrupted``
        (negative case C-5).
        """

        with self._lock:
            self._closing = True
            jobs = list(self._active.values())
        for job in jobs:
            job.cancel_event.set()
        deadline = time.monotonic() + _JOIN_TIMEOUT_SECONDS
        for job in jobs:
            thread = job.thread
            if thread is None or not thread.is_alive():
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning(
                    "async command %s did not stop within %.1fs; the next start will recover it "
                    "as interrupted",
                    job.job_id,
                    _JOIN_TIMEOUT_SECONDS,
                )
                break
            thread.join(remaining)
        with self._lock:
            self._active.clear()


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _job_stream(job: AsyncJob) -> str:
    """Progress events live on ``job:<run_id>`` (clients filter the SSE stream)."""

    return f"job:{job.run_id}"


def _map_job_error(error: BaseException) -> CommandError:
    from rph_service.application import map_handler_error

    return map_handler_error(error)


# --------------------------------------------------------------------------
# restart recovery (negative case C-5)
# --------------------------------------------------------------------------


def recover(runtime: "ServiceRuntime") -> dict[str, Any]:
    """Recover the operations a previous process left ``accepted``/``running``.

    Called once, right after a process takes the data-root instance lock
    (:meth:`ServiceRuntime.open` with ``acquire_lock=True``).  Nothing is
    re-executed: every unfinished command is recorded ``failed`` with the
    ``interrupted`` code (so a retry with the same command id / idempotency key
    replays the failure instead of recomputing), the run registry marks those
    runs ``interrupted`` and stale cancellation requests are dropped.
    """

    interrupted: list[dict[str, Any]] = []
    published: list[int] = []
    with runtime.db.transaction() as conn:
        for row in runtime.db.list_unfinished_operations():
            message = (
                "the service restarted while this command was accepted/running; it was not "
                "re-executed (rule C-5). Submit a new command with a new idempotency key to run "
                "it again."
            )
            error_body = {"code": "interrupted", "message": message, "recovered": True}
            event = events_module.append_event(
                conn,
                stream=f"{row['aggregate_type']}:{row['aggregate_id']}",
                aggregate_type=str(row["aggregate_type"]),
                aggregate_id=str(row["aggregate_id"]),
                event_type="command.failed",
                command_id=str(row["command_id"]),
                actor_id=row["actor_id"],
                actor_kind=row["actor_kind"],
                payload={
                    "command_type": row["command_type"],
                    "error": {"code": "interrupted", "message": message},
                    "recovered": True,
                },
            )
            runtime.db.finish_operation(
                conn,
                str(row["command_id"]),
                status="failed",
                error_json=json.dumps(error_body, ensure_ascii=False, sort_keys=True),
                event_seq=event.seq,
            )
            interrupted.append(
                {
                    "command_id": row["command_id"],
                    "command_type": row["command_type"],
                    "aggregate_type": row["aggregate_type"],
                    "aggregate_id": row["aggregate_id"],
                }
            )
            published.append(event.seq)
        interrupted_runs = runtime.db.interrupt_runs(conn)
        cancelled_requests = runtime.db.clear_cancellations(conn)
    for seq in published:
        runtime.bus.publish(seq)  # no SSE loop is bound yet; harmless no-op
    if interrupted:
        logger.warning(
            "rule C-5 recovery: %d interrupted command(s) were recorded failed (not re-executed); "
            "%d run(s) marked interrupted",
            len(interrupted),
            interrupted_runs,
        )
    return {
        "interrupted_commands": interrupted,
        "interrupted_runs": interrupted_runs,
        "cleared_cancellations": cancelled_requests,
        "recovered_at": to_iso(utc_now()),
    }
