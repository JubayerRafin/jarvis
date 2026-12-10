"""Dashboard login without passwords: a 6-digit code is sent to the owner's
Telegram chat, which only the owner can read. Codes expire after 10 minutes
and allow 5 attempts; at most 5 codes per hour can be requested. A session is
a random token; only its SHA-256 hash is stored."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta
from typing import Callable

from ..boss.notifier import Notifier
from ..core.db import Database
from ..core.kv import KV
from ..timeutil import iso, parse_iso, utcnow

CODE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5
MAX_CODES_PER_HOUR = 5


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class WebAuth:
    def __init__(self, db: Database, kv: KV, telegram: Notifier | None, session_days: int,
                 now: Callable[[], datetime] = utcnow) -> None:
        self.db = db
        self.kv = kv
        self.telegram = telegram      # the raw Telegram notifier: codes never go into the web feed
        self.session_days = session_days
        self._now = now

    async def request_code(self) -> tuple[bool, str]:
        if self.telegram is None:
            return False, "Telegram is not connected, so a login code cannot be sent."
        now = self._now()
        recent = [t for t in self.kv.get("web.code_requests", []) if now - parse_iso(t) < timedelta(hours=1)]
        if len(recent) >= MAX_CODES_PER_HOUR:
            return False, "Too many login codes this hour. Try again later."
        code = f"{secrets.randbelow(1_000_000):06d}"
        self.kv.set("web.code_requests", recent + [iso(now)])
        self.kv.set("web.login", {"hash": _hash(code), "expires": iso(now + CODE_TTL), "attempts": 0})
        await self.telegram.send(f"🔐 JARVIS dashboard login code: {code}\nValid for 10 minutes. "
                                 "If you did not ask for it, ignore this message.")
        return True, "A login code was sent to your Telegram."

    def verify(self, code: str) -> str | None:
        """Returns a new session token, or None."""
        record = self.kv.get("web.login")
        now = self._now()
        if not record or now > parse_iso(record["expires"]) or record["attempts"] >= MAX_ATTEMPTS:
            return None
        record["attempts"] += 1
        self.kv.set("web.login", record)
        if not hmac.compare_digest(record["hash"], _hash(str(code).strip())):
            return None
        self.kv.set("web.login", None)
        token = secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO web_sessions (token_hash, created_at, expires_at, last_seen) VALUES (?,?,?,?)",
                        (_hash(token), iso(now), iso(now + timedelta(days=self.session_days)), iso(now)))
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        row = self.db.query_one("SELECT expires_at FROM web_sessions WHERE token_hash = ?", (_hash(token),))
        if row is None or self._now() > parse_iso(row["expires_at"]):
            return False
        self.db.execute("UPDATE web_sessions SET last_seen = ? WHERE token_hash = ?", (iso(self._now()), _hash(token)))
        return True

    def logout(self, token: str | None) -> None:
        if token:
            self.db.execute("DELETE FROM web_sessions WHERE token_hash = ?", (_hash(token),))
