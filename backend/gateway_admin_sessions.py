import hashlib
import secrets
import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class GatewayAdminSession:
    csrf_token: str
    expires_at: float


class GatewayAdminSessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, GatewayAdminSession] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _key(session_id: str) -> str:
        return hashlib.sha256(session_id.encode("utf-8")).hexdigest()

    def create(self, ttl_seconds: int) -> tuple[str, GatewayAdminSession]:
        session_id = secrets.token_urlsafe(32)
        session = GatewayAdminSession(
            csrf_token=secrets.token_urlsafe(32),
            expires_at=time.monotonic() + ttl_seconds,
        )
        with self._lock:
            self._remove_expired_locked()
            self._sessions[self._key(session_id)] = session
        return session_id, session

    def get(self, session_id: str | None) -> GatewayAdminSession | None:
        if not session_id:
            return None
        key = self._key(session_id)
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                return None
            if session.expires_at <= time.monotonic():
                del self._sessions[key]
                return None
            return session

    def revoke(self, session_id: str | None) -> None:
        if not session_id:
            return
        with self._lock:
            self._sessions.pop(self._key(session_id), None)

    def _remove_expired_locked(self) -> None:
        now = time.monotonic()
        expired_keys = [
            key for key, session in self._sessions.items()
            if session.expires_at <= now
        ]
        for key in expired_keys:
            del self._sessions[key]


gateway_admin_sessions = GatewayAdminSessionStore()
