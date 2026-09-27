# feature_ids: APP-03, NFR-07
"""In-memory UI capabilities; credentials are scoped to one service boot."""
from dataclasses import dataclass
from datetime import datetime, timezone
import secrets
import time
from collections.abc import Callable
from uuid import uuid4

from ccwa.core.errors import AppError


@dataclass
class Session:
    control_session_id: str
    expires_at: float
    lease_until: float
    token_deadline: float
    detached: bool = False


class ControlSessions:
    def __init__(self, instance_id: str, boot_id: str, credential: str,
                 changed: Callable[[], None], *, clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic,
                 detached: Callable[[str], None] | None = None):
        self.instance_id = instance_id
        self.boot_id = boot_id
        self.credential = credential
        self.changed = changed
        self.clock = clock
        self.monotonic = monotonic
        self.on_detach = detached
        self.sessions: dict[str, Session] = {}

    def exchange(self, body: dict) -> dict:
        if set(body) != {"instance_id", "boot_id", "credential"}:
            raise AppError("bad_parameter", details={"field": "body", "reason": "session_fields_required"})
        if (body["instance_id"] != self.instance_id or body["boot_id"] != self.boot_id
                or not isinstance(body["credential"], str)
                or not body["credential"].isascii()
                or not secrets.compare_digest(body["credential"], self.credential)):
            raise AppError("capability_required")
        self.expire()
        if len(self.sessions) >= 64:
            raise AppError("busy", message="Too many active control sessions")
        now = self.clock()
        token = secrets.token_urlsafe(32)
        elapsed = self.monotonic()
        session = Session(str(uuid4()), now + 1800, elapsed + 20, elapsed + 1800)
        self.sessions[token] = session
        self.changed()
        return {"control_session_id": session.control_session_id, "ui_token": token,
                "expires_at": self._timestamp(session.expires_at)}

    @staticmethod
    def _timestamp(seconds: float) -> str:
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")

    def expire(self) -> None:
        now = self.monotonic()
        expired = [token for token, item in self.sessions.items()
                   if min(item.token_deadline, item.lease_until) <= now]
        for token in expired:
            session = self.sessions[token]
            if not session.detached and self.on_detach is not None:
                self.on_detach(session.control_session_id)
            del self.sessions[token]
        if expired:
            self.changed()

    def require(self, token: str | None, *, allow_detached: bool = False) -> Session:
        self.expire()
        session = self.sessions.get(token or "")
        if session is None or (session.detached and not allow_detached):
            raise AppError("capability_required")
        return session

    def heartbeat(self, token: str | None) -> dict:
        session = self.require(token)
        now = self.clock()
        elapsed = self.monotonic()
        session.lease_until = elapsed + 20
        session.token_deadline = elapsed + 1800
        session.expires_at = now + 1800
        # Renewal changes only the private deadline, not the ownership set or
        # recording state. Bumping runtime CAS here would invalidate a user's
        # confirmation every five seconds even when nothing visible changed.
        return {"control_session_id": session.control_session_id,
                "expires_at": self._timestamp(session.expires_at)}

    def detach(self, token: str | None) -> dict:
        session = self.require(token, allow_detached=True)
        if not session.detached:
            if self.on_detach is not None:
                self.on_detach(session.control_session_id)
            session.detached = True
            self.changed()
        return {"control_session_id": session.control_session_id, "detached": True}
