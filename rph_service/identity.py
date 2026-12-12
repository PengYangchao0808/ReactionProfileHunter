"""Credential identity for the local service (rule C3, negative case C-6).

* **human** credentials are redeemed from a one-shot link printed by
  ``rph-serve``; the browser gets an HttpOnly ``SameSite=Strict`` session cookie.
* **agent** credentials are created by a human command (``rph-serve credential
  create`` or ``POST /api/rph/v1/credentials``); the agent sends
  ``Authorization: Bearer <token>``.
* the server stores only ``sha256(token)``; the plaintext is printed once and is
  never persisted (no token appears in the database).
* the authenticated credential is the **only** source of the subject: a body
  ``actor`` field is ignored (rule C3 / C-6).  There is no ``local-dev`` fallback
  (decision D-010), so an unauthenticated call fails loudly.

One-shot link lifecycle: ``issued -> used`` with a TTL of ``link_ttl_seconds``
(10 min).  A second redemption fails closed.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from rph_service.config import ServiceConfig
from rph_service.errors import CommandError, forbidden_actor, unauthenticated
from rph_service.store import ServiceDB, execute, query_one
from rph_service.util import (
    new_token,
    parse_iso,
    to_iso,
    token_digest,
    utc_now,
)

__all__ = ["Actor", "COOKIE_NAME", "IdentityService"]

COOKIE_NAME = "rph_session"
HUMAN = "human"
AGENT = "agent"
_KINDS = (HUMAN, AGENT)
_ACTOR_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$")


@dataclass(frozen=True)
class Actor:
    """The authenticated subject resolved from a credential (never from the body)."""

    actor_id: str
    kind: str
    credential_id: str
    display_name: str
    session_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "actor_id": self.actor_id,
            "kind": self.kind,
            "credential_id": self.credential_id,
            "display_name": self.display_name,
            "session_id": self.session_id,
        }


def _public_credential(row: dict[str, Any]) -> dict[str, Any]:
    """Whitelisted credential view: never exposes the token digest."""

    return {
        "credential_id": row["credential_id"],
        "kind": row["kind"],
        "actor_id": row["actor_id"],
        "display_name": row["display_name"],
        "issued_at": row["issued_at"],
        "expires_at": row["expires_at"],
        "revoked_at": row["revoked_at"],
    }


def _public_link(nonce: str, row: dict[str, Any]) -> dict[str, Any]:
    return {
        "nonce": nonce,
        "url_path": f"/link#{nonce}",
        "credential_id": row["credential_id"],
        "actor_id": row["actor_id"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
    }


class IdentityService:
    """Credential/session/link semantics on top of :class:`ServiceDB`."""

    def __init__(self, db: ServiceDB, config: ServiceConfig) -> None:
        self.db = db
        self.config = config

    # -- clock helpers -----------------------------------------------------
    @staticmethod
    def _now(now: datetime | None) -> datetime:
        return now or utc_now()

    @staticmethod
    def _expired(iso_text: str | None, now: datetime) -> bool:
        if not iso_text:
            return False
        return parse_iso(iso_text) <= now

    # -- credentials -------------------------------------------------------
    def create_credential(
        self,
        *,
        kind: str,
        actor_id: str,
        display_name: str | None = None,
        expires_at: datetime | None = None,
        now: datetime | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Create a credential and return ``(public_row, plaintext_token)``.

        The token is returned exactly once; only its sha256 digest is stored.
        """

        if kind not in _KINDS:
            raise CommandError("invalid_payload", f"credential kind must be one of {list(_KINDS)}")
        if not isinstance(actor_id, str) or not _ACTOR_ID_RE.match(actor_id):
            raise CommandError(
                "invalid_payload",
                "actor_id must match ^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$",
            )
        resolved_name = display_name or actor_id
        if not isinstance(resolved_name, str) or not resolved_name.strip():
            raise CommandError("invalid_payload", "display_name must be a non-empty string")
        moment = self._now(now)
        expiry = expires_at
        if expiry is None and self.config.credential_ttl_seconds is not None:
            expiry = moment + timedelta(seconds=self.config.credential_ttl_seconds)
        token = new_token()
        credential_id = f"cred_{uuid.uuid4().hex[:20]}"
        row = {
            "credential_id": credential_id,
            "kind": kind,
            "actor_id": actor_id,
            "display_name": resolved_name.strip(),
            "token_sha256": token_digest(token),
            "issued_at": to_iso(moment),
            "expires_at": to_iso(expiry) if expiry is not None else None,
            "used_at": None,
            "revoked_at": None,
        }
        with self.db.transaction() as conn:
            execute(
                conn,
                """
                INSERT INTO credentials (
                    credential_id, kind, actor_id, display_name, token_sha256,
                    issued_at, expires_at, used_at, revoked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["credential_id"],
                    row["kind"],
                    row["actor_id"],
                    row["display_name"],
                    row["token_sha256"],
                    row["issued_at"],
                    row["expires_at"],
                    row["used_at"],
                    row["revoked_at"],
                ),
            )
        return _public_credential(row), token

    def list_credentials(self, *, include_revoked: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM credentials"
        if not include_revoked:
            sql += " WHERE revoked_at IS NULL"
        sql += " ORDER BY issued_at ASC, credential_id ASC"
        rows = self.db.query_all(sql)
        return [_public_credential(row) for row in rows]

    def get_credential(self, credential_id: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM credentials WHERE credential_id = ?",
            (credential_id,),
        )
        return dict(row) if row is not None else None

    def revoke_credential(self, credential_id: str, *, now: datetime | None = None) -> bool:
        moment = to_iso(self._now(now))
        with self.db.transaction() as conn:
            cursor = execute(
                conn,
                "UPDATE credentials SET revoked_at = ? WHERE credential_id = ? AND revoked_at IS NULL",
                (moment, credential_id),
            )
            if cursor.rowcount == 0:
                return False
            execute(
                conn,
                "UPDATE sessions SET revoked_at = ? WHERE credential_id = ? AND revoked_at IS NULL",
                (moment, credential_id),
            )
        return True

    def _active_credential_row(self, credential_id: str, now: datetime) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM credentials WHERE credential_id = ?",
            (credential_id,),
        )
        if row is None:
            return None
        if row["revoked_at"] is not None or self._expired(row["expires_at"], now):
            return None
        return dict(row)

    @staticmethod
    def _actor_from_credential(row: dict[str, Any], *, session_id: str | None = None) -> Actor:
        return Actor(
            actor_id=row["actor_id"],
            kind=row["kind"],
            credential_id=row["credential_id"],
            display_name=row["display_name"] or row["actor_id"],
            session_id=session_id,
        )

    # -- sessions ----------------------------------------------------------
    def create_session(
        self,
        credential: dict[str, Any],
        *,
        now: datetime | None = None,
    ) -> tuple[str, str]:
        """Create a browser session for a human credential.

        Returns ``(plaintext_token, expires_at_iso)``; only the digest is stored.
        """

        moment = self._now(now)
        expires_at = moment + timedelta(seconds=self.config.session_ttl_seconds)
        token = new_token()
        session_id = f"ses_{uuid.uuid4().hex[:20]}"
        with self.db.transaction() as conn:
            execute(
                conn,
                """
                INSERT INTO sessions (
                    session_id, token_sha256, credential_id, actor_id,
                    created_at, expires_at, revoked_at
                ) VALUES (?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    session_id,
                    token_digest(token),
                    credential["credential_id"],
                    credential["actor_id"],
                    to_iso(moment),
                    to_iso(expires_at),
                ),
            )
        return token, to_iso(expires_at)

    def resolve_session(self, token: str, *, now: datetime | None = None) -> Actor | None:
        if not token:
            return None
        moment = self._now(now)
        row = self.db.query_one(
            "SELECT * FROM sessions WHERE token_sha256 = ?",
            (token_digest(token),),
        )
        if row is None:
            return None
        if row["revoked_at"] is not None or self._expired(row["expires_at"], moment):
            return None
        credential = self._active_credential_row(row["credential_id"], moment)
        if credential is None:
            return None
        return self._actor_from_credential(credential, session_id=row["session_id"])

    def resolve_bearer(self, token: str, *, now: datetime | None = None) -> Actor | None:
        if not token:
            return None
        moment = self._now(now)
        row = self.db.query_one(
            "SELECT * FROM credentials WHERE token_sha256 = ?",
            (token_digest(token),),
        )
        if row is None:
            return None
        if row["revoked_at"] is not None or self._expired(row["expires_at"], moment):
            return None
        return self._actor_from_credential(row)

    # -- request authentication (rule C3) ---------------------------------
    def authenticate(
        self,
        *,
        cookie_token: str | None = None,
        bearer_token: str | None = None,
        now: datetime | None = None,
    ) -> Actor:
        """Resolve the actor from credentials only; the body ``actor`` is never read."""

        if bearer_token:
            actor = self.resolve_bearer(bearer_token, now=now)
            if actor is None:
                raise unauthenticated("the bearer token is invalid, revoked or expired")
            return actor
        if cookie_token:
            actor = self.resolve_session(cookie_token, now=now)
            if actor is None:
                raise unauthenticated("the session is invalid or expired; open a fresh one-time link")
            return actor
        raise unauthenticated()

    # -- one-shot human links ---------------------------------------------
    def issue_link(
        self,
        *,
        actor_id: str | None = None,
        credential_id: str | None = None,
        ttl_seconds: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Issue a single-use human login link (returns the only plaintext nonce)."""

        moment = self._now(now)
        if credential_id is not None:
            credential = self._active_credential_row(credential_id, moment)
            if credential is None:
                raise CommandError("not_found", "credential does not exist or is not active")
        else:
            credential = self._find_active_human(actor_id, moment)
            if credential is None:
                raise CommandError("not_found", "no active human credential to issue a link for")
        if credential["kind"] != HUMAN:
            raise forbidden_actor("one-time links are only issued to human credentials")
        ttl = int(ttl_seconds if ttl_seconds is not None else self.config.link_ttl_seconds)
        nonce = new_token()
        expires_at = to_iso(moment + timedelta(seconds=ttl))
        row = {
            "credential_id": credential["credential_id"],
            "actor_id": credential["actor_id"],
            "created_at": to_iso(moment),
            "expires_at": expires_at,
        }
        with self.db.transaction() as conn:
            execute(
                conn,
                """
                INSERT INTO login_links (nonce_sha256, credential_id, actor_id, created_at, expires_at, used_at)
                VALUES (?, ?, ?, ?, ?, NULL)
                """,
                (
                    token_digest(nonce),
                    row["credential_id"],
                    row["actor_id"],
                    row["created_at"],
                    row["expires_at"],
                ),
            )
        return _public_link(nonce, row)

    def redeem_link(self, nonce: str, *, now: datetime | None = None) -> dict[str, Any]:
        """Exchange a one-shot link nonce for a browser session (single use)."""

        if not isinstance(nonce, str) or not nonce:
            raise unauthenticated("the one-time link is invalid")
        moment = self._now(now)
        digest = token_digest(nonce)
        with self.db.transaction() as conn:
            row = query_one(conn, "SELECT * FROM login_links WHERE nonce_sha256 = ?", (digest,))
            if row is None:
                raise unauthenticated("the one-time link is invalid")
            if row["used_at"] is not None:
                raise unauthenticated("the one-time link has already been used")
            if self._expired(row["expires_at"], moment):
                raise unauthenticated("the one-time link has expired")
            credential = self._active_credential_row(row["credential_id"], moment)
            if credential is None:
                raise unauthenticated("the credential behind the link is no longer active")
            cursor = execute(
                conn,
                "UPDATE login_links SET used_at = ? WHERE nonce_sha256 = ? AND used_at IS NULL",
                (to_iso(moment), digest),
            )
            if cursor.rowcount == 0:  # pragma: no cover - serialised by BEGIN IMMEDIATE
                raise unauthenticated("the one-time link has already been used")
            token = new_token()
            session_id = f"ses_{uuid.uuid4().hex[:20]}"
            expires_at = to_iso(moment + timedelta(seconds=self.config.session_ttl_seconds))
            execute(
                conn,
                """
                INSERT INTO sessions (
                    session_id, token_sha256, credential_id, actor_id,
                    created_at, expires_at, revoked_at
                ) VALUES (?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    session_id,
                    token_digest(token),
                    credential["credential_id"],
                    credential["actor_id"],
                    to_iso(moment),
                    expires_at,
                ),
            )
        return {
            "actor": self._actor_from_credential(credential, session_id=session_id).to_dict(),
            "session_token": token,
            "session_id": session_id,
            "expires_at": expires_at,
        }

    def _find_active_human(self, actor_id: str | None, now: datetime) -> dict[str, Any] | None:
        if actor_id is not None:
            rows = self.db.query_all(
                "SELECT * FROM credentials WHERE kind = ? AND actor_id = ? ORDER BY issued_at DESC",
                (HUMAN, actor_id),
            )
        else:
            rows = self.db.query_all(
                "SELECT * FROM credentials WHERE kind = ? ORDER BY issued_at ASC",
                (HUMAN,),
            )
        for row in rows:
            if row["revoked_at"] is None and not self._expired(row["expires_at"], now):
                return dict(row)
        return None

    def bootstrap_human(
        self,
        *,
        actor_id: str = "human",
        display_name: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Ensure a human credential exists and mint a fresh one-shot link for it.

        Used by ``rph-serve serve`` on startup: the printed link is the only way
        to obtain a browser session (rule C3).
        """

        moment = self._now(now)
        credential = self._find_active_human(actor_id, moment)
        if credential is None:
            public, _token = self.create_credential(
                kind=HUMAN,
                actor_id=actor_id,
                display_name=display_name or actor_id,
                now=moment,
            )
            credential = self.get_credential(public["credential_id"])
        assert credential is not None  # just created or found
        link = self.issue_link(credential_id=credential["credential_id"], now=moment)
        return {"credential": _public_credential(credential), "link": link}
