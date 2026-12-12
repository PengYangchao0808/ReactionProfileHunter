"""Versioned event log and SSE stream (section 10.2 / 10.5).

Design choices (recon section 4, risk R7):

* events are **persisted first** and pushed second -- the log is the replay
  authority, the in-process bus is only a wake-up hint;
* SSE replays from the log with the standard ``Last-Event-ID`` cursor (the
  header wins over the ``after_seq`` query parameter); each frame carries
  ``id: <seq>``;
* a client cursor **ahead of the retained head** receives one synthetic
  ``resync`` frame instead of silence (the browser then re-fetches a snapshot);
* the stream is cursor re-read from SQLite on every wake-up, so a subscriber can
  never miss or duplicate an event because of a queue race;
* no hash chain, no generic outbox -- just a versioned ``events`` table.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from dataclasses import dataclass
from typing import Any, AsyncIterator

from rph_service.store import ServiceDB, execute, query_one
from rph_service.util import new_event_id, to_iso, utc_now

__all__ = [
    "EventBus",
    "EventRecord",
    "append_event",
    "head_seq",
    "read_events",
    "resync_frame",
    "sse_stream",
]

logger = logging.getLogger(__name__)

_SSE_KEEPALIVE_SECONDS = 15.0
_SSE_POLL_SECONDS = 0.2


@dataclass(frozen=True)
class EventRecord:
    """One committed row of the versioned event log."""

    seq: int
    event_id: str
    stream: str
    aggregate_type: str
    aggregate_id: str
    event_type: str
    command_id: str | None
    actor_id: str | None
    actor_kind: str | None
    payload: dict[str, Any]
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "seq": self.seq,
            "stream": self.stream,
            "aggregate": {"type": self.aggregate_type, "id": self.aggregate_id},
            "event_type": self.event_type,
            "command_id": self.command_id,
            "actor": {"actor_id": self.actor_id, "kind": self.actor_kind}
            if self.actor_id is not None
            else None,
            "payload": self.payload,
            "created_at": self.created_at,
        }

    def sse_frame(self) -> str:
        data = json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))
        return f"id: {self.seq}\nevent: {self.event_type}\ndata: {data}\n\n"


def _event_from_row(row: dict[str, Any]) -> EventRecord:
    try:
        payload = json.loads(row["payload_json"])
    except json.JSONDecodeError:  # pragma: no cover - defensive
        logger.warning("event %s has a non-JSON payload; exposing it as empty", row["event_id"])
        payload = {}
    return EventRecord(
        seq=int(row["seq"]),
        event_id=row["event_id"],
        stream=row["stream"],
        aggregate_type=row["aggregate_type"],
        aggregate_id=row["aggregate_id"],
        event_type=row["event_type"],
        command_id=row["command_id"],
        actor_id=row["actor_id"],
        actor_kind=row["actor_kind"],
        payload=payload if isinstance(payload, dict) else {},
        created_at=row["created_at"],
    )


def append_event(
    conn: Any,
    *,
    stream: str,
    aggregate_type: str,
    aggregate_id: str,
    event_type: str,
    payload: dict[str, Any] | None = None,
    command_id: str | None = None,
    actor_id: str | None = None,
    actor_kind: str | None = None,
    created_at: str | None = None,
) -> EventRecord:
    """Append one event inside the caller's short transaction.

    The caller commits, then calls :meth:`EventBus.publish` -- a rolled-back
    transaction never reaches an SSE client.
    """

    moment = created_at or to_iso(utc_now())
    record = EventRecord(
        seq=0,
        event_id=new_event_id(),
        stream=stream,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        event_type=event_type,
        command_id=command_id,
        actor_id=actor_id,
        actor_kind=actor_kind,
        payload=dict(payload or {}),
        created_at=moment,
    )
    execute(
        conn,
        """
        INSERT INTO events (
            event_id, stream, aggregate_type, aggregate_id, event_type,
            command_id, actor_id, actor_kind, payload_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record.event_id,
            record.stream,
            record.aggregate_type,
            record.aggregate_id,
            record.event_type,
            record.command_id,
            record.actor_id,
            record.actor_kind,
            json.dumps(record.payload, ensure_ascii=False, sort_keys=True),
            record.created_at,
        ),
    )
    seq_to_fetch = query_one(conn, "SELECT last_insert_rowid() AS seq")["seq"]
    # ``seq`` is AUTOINCREMENT so the assigned value equals the inserted row's id.
    return EventRecord(
        seq=int(seq_to_fetch),
        event_id=record.event_id,
        stream=record.stream,
        aggregate_type=record.aggregate_type,
        aggregate_id=record.aggregate_id,
        event_type=record.event_type,
        command_id=record.command_id,
        actor_id=record.actor_id,
        actor_kind=record.actor_kind,
        payload=record.payload,
        created_at=record.created_at,
    )


def head_seq(db: ServiceDB) -> int:
    row = db.query_one("SELECT COALESCE(MAX(seq), 0) AS head FROM events")
    return int(row["head"]) if row is not None else 0


def read_events(
    db: ServiceDB,
    *,
    after_seq: int = 0,
    stream: str | None = None,
    limit: int = 500,
) -> list[EventRecord]:
    """Committed events with ``seq > after_seq``, oldest first.

    ``stream is None`` or ``"global"`` selects every stream; any other value is
    matched exactly (``project:<id>``, ``paper:<p>/<paper>``, ...).
    """

    bounded_limit = max(1, min(int(limit), 5000))
    if stream is None or stream == "global":
        rows = db.query_all(
            "SELECT * FROM events WHERE seq > ? ORDER BY seq ASC LIMIT ?",
            (int(after_seq), bounded_limit),
        )
    else:
        rows = db.query_all(
            "SELECT * FROM events WHERE seq > ? AND stream = ? ORDER BY seq ASC LIMIT ?",
            (int(after_seq), stream, bounded_limit),
        )
    return [_event_from_row(row) for row in rows]


def resync_frame(head: int, *, reason: str = "cursor_ahead_of_head") -> str:
    data = json.dumps(
        {"reason": reason, "head_seq": head},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"id: {head}\nevent: resync\ndata: {data}\n\n"


class EventBus:
    """In-process wake-up fan-out for live SSE connections.

    It only carries sequence numbers: subscribers always re-read the log, which
    is authoritative.  A worker thread publishing from outside the event loop is
    safe (``loop.call_soon_threadsafe``); with no loop bound (CLI-invoked
    commands) publishing is a no-op and the SSE stream falls back to polling.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[int, asyncio.Queue[int]] = {}
        self._next_id = 0
        self._loop: asyncio.AbstractEventLoop | None = None

    # -- loop binding ------------------------------------------------------
    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def unbind_loop(self) -> None:
        self._loop = None

    # -- subscribe/publish -------------------------------------------------
    def subscribe(self) -> tuple[int, asyncio.Queue[int]]:
        queue: asyncio.Queue[int] = asyncio.Queue(maxsize=256)
        with self._lock:
            self._next_id += 1
            subscriber_id = self._next_id
            self._subscribers[subscriber_id] = queue
        return subscriber_id, queue

    def unsubscribe(self, subscriber_id: int) -> None:
        with self._lock:
            self._subscribers.pop(subscriber_id, None)

    def publish(self, seq: int) -> None:
        """Wake every live subscriber after a committed event (thread-safe)."""

        loop = self._loop
        with self._lock:
            queues = list(self._subscribers.values())
        if not queues:
            return
        if loop is None or loop.is_closed():
            return
        for queue in queues:
            try:
                loop.call_soon_threadsafe(_offer, queue, seq)
            except RuntimeError:  # pragma: no cover - loop shutting down
                return

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def close(self) -> None:
        with self._lock:
            self._subscribers.clear()


def _offer(queue: asyncio.Queue[int], seq: int) -> None:
    """Drop the oldest hint when a slow client's queue is full (resync covers it)."""

    try:
        queue.put_nowait(seq)
    except asyncio.QueueFull:
        try:
            queue.get_nowait()
            queue.put_nowait(seq)
        except (asyncio.QueueEmpty, asyncio.QueueFull):  # pragma: no cover - defensive
            pass


async def sse_stream(
    db: ServiceDB,
    bus: EventBus,
    *,
    after_seq: int = 0,
    stream: str | None = None,
    follow: bool = True,
    keepalive_seconds: float = _SSE_KEEPALIVE_SECONDS,
    poll_seconds: float = _SSE_POLL_SECONDS,
) -> AsyncIterator[str]:
    """Yield SSE frames: backlog, then live events while ``follow``.

    The subscriber is registered **before** the backlog is read (recon section
    4): an event committed in between is found by the live cursor, exactly once,
    because both paths are ``seq > cursor`` queries on the same log.
    """

    subscriber_id, queue = bus.subscribe()
    cursor = max(0, int(after_seq))
    last_write = 0.0

    def frames_since(position: int) -> list[EventRecord]:
        return read_events(db, after_seq=position, stream=stream)

    try:
        head = head_seq(db)
        if cursor > head:
            # The client claims a cursor the service has never assigned (fresh DB,
            # retention window, ...).  Ask it to re-fetch a snapshot.
            yield resync_frame(head)
            cursor = head
        else:
            while True:
                batch = frames_since(cursor)
                if not batch:
                    break
                for event in batch:
                    yield event.sse_frame()
                    cursor = event.seq
                if len(batch) < 500:
                    break
        if not follow:
            return
        while True:
            head = head_seq(db)
            if cursor > head:
                yield resync_frame(head)
                cursor = head
            advanced = False
            for event in frames_since(cursor):
                yield event.sse_frame()
                cursor = event.seq
                advanced = True
            if advanced:
                last_write = asyncio.get_running_loop().time()
                continue
            try:
                await asyncio.wait_for(queue.get(), timeout=poll_seconds)
            except asyncio.TimeoutError:
                if keepalive_seconds > 0:
                    now = asyncio.get_running_loop().time()
                    if now - last_write >= keepalive_seconds:
                        yield ": keep-alive\n\n"
                        last_write = now
                continue
            # A hint arrived; loop back and re-read the authoritative log.
    finally:
        bus.unsubscribe(subscriber_id)
