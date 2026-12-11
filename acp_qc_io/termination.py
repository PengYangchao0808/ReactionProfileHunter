"""Termination evidence, job boundaries and the ORCA program banner.

Moved verbatim from the legacy RPH code (see the ledger in the report):

* ``rph_core.utils.orca_failure_classifier._NORMAL_TERMINATION_PATTERN``
  (``ORCA TERMINATED NORMALLY``, case-insensitive) and its abnormal markers
  ``ORCA terminated abnormally`` / ``ORCA finished with error``;
* ``rph_core.utils.orca_interface._ORCA_VERSION_RE``
  (``Program\\s+Version\\s+([^\\n\\r]+)``) behind
  ``extract_orca_version_from_output``;
* the generic ``Normal termination`` banner that
  ``rph_core.v5.planning.executor.terminated_normally`` accepts (other engines).

Job boundaries are a documented heuristic: a job starts at the ORCA start
banner (the ``* O   R   C   A *`` box) and ends with its termination record.
Only the **last** job of a file is "final"; earlier jobs are reported through
``MULTIPLE_JOBS_IN_OUTPUT`` and :func:`jobs`.  A text with no banner at all is
one job with an unknown termination -- it may be truncated, killed or still
running, and no parser in this package calls such a result complete.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace

from acp_qc_io._core import (
    SourceText,
    build_result,
    decode_source,
    empty_input_diagnostics,
    line_number,
)
from acp_qc_io.types import (
    ABNORMAL_TERMINATION,
    MISSING_PROGRAM_VERSION,
    MISSING_TERMINATION_RECORD,
    MULTIPLE_JOBS_IN_OUTPUT,
    NOT_APPLICABLE_TERMINATION,
    TRUNCATED_OUTPUT,
    UNKNOWN_TERMINATION,
    Diagnostic,
    ParseResult,
    TerminationEvidence,
)

__all__ = [
    "Document",
    "JobRecord",
    "data_diagnostics",
    "data_document",
    "jobs",
    "output_diagnostics",
    "output_document",
    "program_version",
    "termination_evidence",
]

#: The ORCA start banner: ``* O   R   C   A *``.
_JOB_START_RE = re.compile(r"^[ \t]*\*[ \t]+O[ \t]+R[ \t]+C[ \t]+A[ \t]+\*[ \t]*\r?$", re.MULTILINE)

# (legacy) ORCA termination records, case-insensitive.  Group order == key of
# ``_KIND_BY_GROUP`` (1-based group number).
_ORCA_TERMINATION_RE = re.compile(
    r"(ORCA\s+TERMINATED\s+NORMALLY)"
    r"|(ORCA\s+TERMINATED\s+ABNORMALLY)"
    r"|(ORCA\s+finished\s+by\s+error\s+termination\s+in\s+\S+)"
    r"|(ORCA\s+finished\s+with\s+error[^\n]*)",
    re.IGNORECASE,
)
# (legacy executor) generic engine banner, case-sensitive as in the old code.
_GENERIC_NORMAL_RE = re.compile(r"Normal termination[^\n]*")

_KIND_BY_GROUP = {
    1: "orca_terminated_normally",
    2: "orca_terminated_abnormally",
    3: "orca_error_termination",
    4: "orca_finished_with_error",
}

#: Records that only a running calculation writes.  Text after the last
#: termination record that contains one of them is an unfinished job, not a
#: footer; text without them (``TOTAL RUN TIME: ...``) belongs to the job that
#: just terminated.
_JOB_RECORD_RE = re.compile(
    r"FINAL\s+SINGLE\s+POINT\s+ENERGY"
    r"|GEOMETRY\s+OPTIMIZATION\s+CYCLE"
    r"|VIBRATIONAL\s+FREQUENCIES"
    r"|CARTESIAN\s+COORDINATES"
    r"|SCF\s+ITERATIONS"
    r"|THERMOCHEMISTRY",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class JobRecord:
    """One calculation inside a file (``[start_offset, end_offset)``)."""

    index: int
    first_line: int
    last_line: int
    start_offset: int
    end_offset: int
    termination: TerminationEvidence
    has_start_banner: bool
    #: last ``FINAL SINGLE POINT ENERGY`` (Hartree) this job printed, if any
    final_energy_hartree: float | None = None


@dataclass(frozen=True)
class Document:
    """A decoded input with its job spans and the shared diagnostics."""

    source: SourceText
    jobs: tuple[JobRecord, ...]

    @property
    def text(self) -> str:
        return self.source.text

    @property
    def is_empty(self) -> bool:
        return self.source.is_empty

    @property
    def final_job(self) -> JobRecord | None:
        return self.jobs[-1] if self.jobs else None

    @property
    def final_text(self) -> str:
        job = self.final_job
        if job is None:
            return ""
        return self.source.text[job.start_offset:job.end_offset]

    @property
    def final_offset(self) -> int:
        job = self.final_job
        return 0 if job is None else job.start_offset

    @property
    def termination(self) -> TerminationEvidence:
        job = self.final_job
        if job is None:
            return UNKNOWN_TERMINATION if self.is_empty else NOT_APPLICABLE_TERMINATION
        return job.termination


def _line_span(text: str, start: int, end: int) -> tuple[int, int]:
    line_start = text.rfind("\n", 0, start) + 1
    newline = text.find("\n", end)
    line_end = len(text) if newline < 0 else newline + 1
    return line_start, line_end


def _split_jobs(text: str) -> tuple[JobRecord, ...]:
    """Split an output stream into jobs (banner start -> termination record)."""

    markers: list[tuple[int, int, int, str, int]] = []
    for match in _JOB_START_RE.finditer(text):
        line_start, line_end = _line_span(text, match.start(), match.end())
        markers.append((line_start, 1, line_end, "start", 0))
    for match in _ORCA_TERMINATION_RE.finditer(text):
        group = next(index for index in range(1, 5) if match.group(index) is not None)
        line_start, line_end = _line_span(text, match.start(), match.end())
        markers.append((line_start, 0, line_end, "termination", group))
    for match in _GENERIC_NORMAL_RE.finditer(text):
        line_start, line_end = _line_span(text, match.start(), match.end())
        markers.append((line_start, 0, line_end, "termination", 5))
    # termination records on a line win over a start banner on the same line
    markers.sort(key=lambda item: (item[0], item[1], item[2]))

    jobs: list[JobRecord] = []
    state = {"start": 0, "has_start": False}

    def flush(end_offset: int, *, force: bool = False) -> None:
        segment = text[state["start"]:end_offset]
        # A segment is "insubstantial" when it is neither opened by a start
        # banner nor closed by a termination record nor holds calculation
        # records: it is a footer (joined to the previous job) or a preamble
        # (joined to the next one).  A termination record always closes a job.
        insubstantial = (
            not force
            and not state["has_start"]
            and not _JOB_RECORD_RE.search(segment)
        )
        if insubstantial:
            if jobs:
                # footer of the job that just terminated (e.g. TOTAL RUN TIME)
                previous = jobs[-1]
                jobs[-1] = replace(
                    previous,
                    end_offset=end_offset,
                    last_line=line_number(text, max(previous.start_offset, end_offset - 1)),
                )
                state["start"] = end_offset
            # else: preamble -- it travels with the next job
            state["has_start"] = False
            return
        jobs.append(
            JobRecord(
                index=len(jobs),
                first_line=line_number(text, state["start"]),
                last_line=line_number(text, max(state["start"], end_offset - 1)),
                start_offset=state["start"],
                end_offset=end_offset,
                termination=UNKNOWN_TERMINATION,
                has_start_banner=state["has_start"],
            )
        )
        state.update(start=end_offset, has_start=False)

    for line_start, _rank, line_end, kind, tag in markers:
        if kind == "start":
            if line_start > state["start"]:
                flush(line_start)
            state["has_start"] = True
            continue
        if line_end <= state["start"] and jobs:
            continue  # a second record on an already closed line
        opened = len(jobs)
        flush(line_end, force=True)
        if len(jobs) == opened:
            continue  # footer of an already terminated job: keep its first record
        line = text[line_start:line_end].strip()
        evidence = TerminationEvidence(
            state="abnormal" if tag in (2, 3, 4) else "normal",
            line=line,
            line_number=line_number(text, line_start),
            kind="generic_normal_termination" if tag == 5 else _KIND_BY_GROUP[tag],
        )
        jobs[-1] = replace(jobs[-1], termination=evidence)
    flush(len(text))
    if not jobs:
        last_line = max(1, line_number(text, len(text) - 1)) if text else 1
        return (JobRecord(0, 1, last_line, 0, len(text), UNKNOWN_TERMINATION, False),)
    return tuple(
        replace(job, final_energy_hartree=_job_energy(text, job.start_offset, job.end_offset))
        for job in jobs
    )


#: (legacy, verbatim) ``executor._FINAL_ENERGY_RE`` -- the last match inside a
#: job span is that job's final single-point energy.
FINAL_ENERGY_RE = re.compile(r"FINAL SINGLE POINT ENERGY\s+([-+]?\d+\.\d+(?:[Ee][-+]?\d+)?)")


def _job_energy(text: str, start: int, end: int) -> float | None:
    """Last finite ``FINAL SINGLE POINT ENERGY`` inside ``text[start:end]``."""

    found = None
    for match in FINAL_ENERGY_RE.finditer(text, start, end):
        found = match
    if found is None:
        return None
    value = float(found.group(1))
    return value if math.isfinite(value) else None


def _termination_diagnostics(document: Document) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    job = document.final_job
    if job is None:
        return diagnostics
    termination = job.termination
    if termination.state == "abnormal":
        diagnostics.append(
            Diagnostic(
                ABNORMAL_TERMINATION,
                message="ORCA reports an abnormal termination; values read from this output are not final",
                line_number=termination.line_number,
                evidence=termination.line,
            )
        )
    elif termination.state == "unknown":
        diagnostics.append(
            Diagnostic(
                MISSING_TERMINATION_RECORD,
                message=(
                    "no ORCA termination record: the output is truncated, the process was "
                    "killed, or the job is still running"
                ),
                line_number=job.last_line,
            )
        )
        job_text = document.source.text[job.start_offset:job.end_offset]
        if job_text and not job_text.endswith(("\n", "\r")):
            diagnostics.append(
                Diagnostic(
                    TRUNCATED_OUTPUT,
                    message="the output ends in the middle of a line (no final line break)",
                    line_number=job.last_line,
                    evidence=job_text.rsplit("\n", 1)[-1][:200],
                )
            )
    if len(document.jobs) > 1:
        earlier = ", ".join(
            f"#{item.index + 1} lines {item.first_line}-{item.last_line} "
            f"({item.termination.state}, "
            + (
                f"E={item.final_energy_hartree} Hartree"
                if item.final_energy_hartree is not None
                else "no energy line"
            )
            + ")"
            for item in document.jobs[:-1]
        )
        diagnostics.append(
            Diagnostic(
                MULTIPLE_JOBS_IN_OUTPUT,
                severity="warning",
                message=(
                    f"{len(document.jobs)} calculations in one output; only the last job "
                    f"(lines {job.first_line}-{job.last_line}) is final. Earlier: {earlier}"
                ),
                line_number=job.first_line,
            )
        )
    return diagnostics


def output_document(source: str | bytes) -> Document:
    """Decode an ORCA output stream and split it into jobs."""

    decoded = decode_source(source)
    if decoded.is_empty:
        return Document(source=decoded, jobs=())
    return Document(source=decoded, jobs=_split_jobs(decoded.text))


def data_document(source: str | bytes) -> Document:
    """Decode a data file (XYZ trajectory, ``.hess``, scan ledger)."""

    decoded = decode_source(source)
    if decoded.is_empty:
        return Document(source=decoded, jobs=())
    text = decoded.text
    last_line = line_number(text, len(text) - 1)
    job = JobRecord(0, 1, last_line, 0, len(text), NOT_APPLICABLE_TERMINATION, False)
    return Document(source=decoded, jobs=(job,))


def output_diagnostics(document: Document) -> list[Diagnostic]:
    """Shared diagnostics of an output stream: input, termination, jobs."""

    return [*empty_input_diagnostics(document.source), *_termination_diagnostics(document)]


def data_diagnostics(document: Document) -> list[Diagnostic]:
    """Shared diagnostics of a data file: input only (termination is n/a)."""

    return empty_input_diagnostics(document.source)


def termination_evidence(source: str | bytes) -> ParseResult[TerminationEvidence]:
    """Report the termination record of the final job with its evidence line."""

    document = output_document(source)
    diagnostics = output_diagnostics(document)
    value = document.termination if document.final_job is not None else None
    return build_result(value, diagnostics, source=document.source, termination=document.termination)


def jobs(source: str | bytes) -> ParseResult[tuple[JobRecord, ...]]:
    """List every calculation in an output; the last one is the final job."""

    document = output_document(source)
    diagnostics = output_diagnostics(document)
    return build_result(
        document.jobs or None, diagnostics, source=document.source, termination=document.termination
    )


_ORCA_VERSION_RE = re.compile(r"Program\s+Version\s+([^\n\r]+)", re.IGNORECASE)


def program_version(source: str | bytes) -> ParseResult[str]:
    """Program version printed in the final job banner (legacy regex)."""

    document = output_document(source)
    diagnostics = output_diagnostics(document)
    value = None
    if document.final_job is not None:
        match = _ORCA_VERSION_RE.search(document.final_text)
        if match is not None:
            value = match.group(1).strip()
        else:
            diagnostics.append(
                Diagnostic(MISSING_PROGRAM_VERSION, message="no 'Program Version' banner in the final job")
            )
    return build_result(value, diagnostics, source=document.source, termination=document.termination)
