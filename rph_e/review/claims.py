"""Per-paper review claims (TASKBOOK 3.3 concurrency protocol 1).

* granularity is one paper, TTL 120 s, renewed every 30 s by the UI;
* the **server** clock decides expiry — a client clock is never consulted;
* the subject comes from the local session / Access JWT, never from the body;
* an effective claim held by someone else answers ``423 claim_held`` and the
  caller keeps browsing;
* a refresh by the same subject resumes the still-valid claim instead of
  creating a second one.

Claims are intentionally process-local: they are leases, not history. Losing
them on restart is safe because the UI re-acquires and the TTL expires them.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from rph_e.review.errors import ReviewError

__all__ = ["Claim", "ClaimStore", "DEFAULT_TTL_SECONDS"]

#: TASKBOOK 3.3: claim TTL is 120 seconds.
DEFAULT_TTL_SECONDS = 120

Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass
class Claim:
    """One lease on one paper, serialised exactly as ``contracts/v2`` ``Claim``."""

    project_id: str
    paper_id: str
    claim_id: str
    actor_id: str
    expires_at: datetime

    def to_wire(self) -> dict[str, str]:
        return {
            "project_id": self.project_id,
            "paper_id": self.paper_id,
            "claim_id": self.claim_id,
            "actor_id": self.actor_id,
            "expires_at": _iso(self.expires_at),
        }


class ClaimStore:
    """In-memory claim registry keyed by ``(project_id, paper_id)``."""

    def __init__(self, *, ttl_seconds: int = DEFAULT_TTL_SECONDS, clock: Clock | None = None) -> None:
        self.ttl_seconds = ttl_seconds
        self.clock = clock or _utc_now
        self._claims: dict[tuple[str, str], Claim] = {}
        self._lock = threading.Lock()

    # -- helpers ----------------------------------------------------------
    @staticmethod
    def _key(ref: dict[str, str]) -> tuple[str, str]:
        return (ref["project_id"], ref["paper_id"])

    def _expired(self, claim: Claim, now: datetime) -> bool:
        return claim.expires_at <= now

    def _claim_held(self, claim: Claim) -> ReviewError:
        return ReviewError(
            "claim_held",
            f"paper is claimed by {claim.actor_id} until {_iso(claim.expires_at)}",
            claim_expires_at=_iso(claim.expires_at),
        )

    def _extended(self, current: Claim, now: datetime) -> datetime:
        """A later expiry for a resumed/renewed lease.

        Wire timestamps have second resolution, so a lease resumed within the
        same second would otherwise carry an *identical* ``expires_at`` and the
        compare-and-release in :meth:`release` could not tell the previous page's
        stale release from the live one. The expiry therefore strictly increases.
        """
        candidate = now + timedelta(seconds=self.ttl_seconds)
        if candidate <= current.expires_at:
            candidate = current.expires_at + timedelta(seconds=1)
        return candidate

    # -- operations -------------------------------------------------------
    def acquire(self, ref: dict[str, str], actor_id: str) -> dict[str, str]:
        """Create or resume the claim for *actor_id*."""
        if not actor_id:
            raise ReviewError("claim_required", "an actor identity is required to claim a paper")
        now = self.clock()
        key = self._key(ref)
        with self._lock:
            current = self._claims.get(key)
            if current is not None and not self._expired(current, now):
                if current.actor_id != actor_id:
                    raise self._claim_held(current)
                # Refresh by the same subject resumes the same claim id.
                current.expires_at = self._extended(current, now)
                return current.to_wire()
            claim = Claim(
                project_id=key[0],
                paper_id=key[1],
                claim_id=f"clm_{uuid.uuid4().hex[:20]}",
                actor_id=actor_id,
                expires_at=now + timedelta(seconds=self.ttl_seconds),
            )
            self._claims[key] = claim
            return claim.to_wire()

    def renew(self, ref: dict[str, str], claim_id: str, actor_id: str) -> dict[str, str]:
        """Extend an existing claim; ``claim_id`` and subject must both match."""
        now = self.clock()
        key = self._key(ref)
        with self._lock:
            current = self._claims.get(key)
            if current is None:
                raise ReviewError("claim_expired", "no claim exists for this paper; acquire a new one")
            if self._expired(current, now):
                self._claims.pop(key, None)
                raise ReviewError(
                    "claim_expired",
                    "the claim has expired; acquire a new one",
                    claim_expires_at=_iso(current.expires_at),
                )
            if current.actor_id != actor_id:
                raise self._claim_held(current)
            if current.claim_id != claim_id:
                raise ReviewError(
                    "claim_expired",
                    "this claim id is no longer the active claim for the paper",
                    claim_expires_at=_iso(current.expires_at),
                )
            current.expires_at = self._extended(current, now)
            return current.to_wire()

    def release(
        self,
        ref: dict[str, str],
        claim_id: str,
        actor_id: str,
        expected_expires_at: str | None = None,
    ) -> None:
        """Drop the claim. Releasing an already-gone claim is a no-op.

        *expected_expires_at* makes the release a compare-and-release. A refresh
        by the same subject **resumes the same claim id** (see :meth:`acquire`),
        so the old page's "release on leave" can arrive after the new page has
        already renewed the lease. With the old page's last known ``expires_at``
        the server recognises that stale release and leaves the live lease alone.
        """
        now = self.clock()
        key = self._key(ref)
        with self._lock:
            current = self._claims.get(key)
            if current is None or self._expired(current, now):
                self._claims.pop(key, None)
                return
            if current.actor_id != actor_id:
                raise self._claim_held(current)
            if current.claim_id != claim_id:
                raise ReviewError(
                    "claim_expired",
                    "this claim id is no longer the active claim for the paper",
                    claim_expires_at=_iso(current.expires_at),
                )
            if expected_expires_at is not None and _iso(current.expires_at) != expected_expires_at:
                # The lease was renewed by a newer page of the same subject.
                return
            self._claims.pop(key, None)

    def require(self, ref: dict[str, str], claim_id: str, actor_id: str) -> dict[str, str]:
        """Validate the claim a command carries, or raise the wire error."""
        now = self.clock()
        key = self._key(ref)
        with self._lock:
            current = self._claims.get(key)
            if current is None:
                raise ReviewError("claim_required", "acquire a claim before submitting a review command")
            if self._expired(current, now):
                self._claims.pop(key, None)
                raise ReviewError(
                    "claim_expired",
                    "the claim has expired; re-acquire before submitting",
                    claim_expires_at=_iso(current.expires_at),
                )
            if current.actor_id != actor_id:
                raise self._claim_held(current)
            if current.claim_id != claim_id:
                raise ReviewError(
                    "claim_expired",
                    "the command was signed with a stale claim id",
                    claim_expires_at=_iso(current.expires_at),
                )
            return current.to_wire()

    def peek(self, ref: dict[str, str]) -> dict[str, str] | None:
        """The effective claim for a paper, or ``None`` (expired claims dropped)."""
        now = self.clock()
        key = self._key(ref)
        with self._lock:
            current = self._claims.get(key)
            if current is None:
                return None
            if self._expired(current, now):
                self._claims.pop(key, None)
                return None
            return current.to_wire()

    def clear(self) -> None:
        with self._lock:
            self._claims.clear()
