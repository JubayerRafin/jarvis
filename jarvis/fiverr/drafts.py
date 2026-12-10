"""Draft store, seller profile, and Fiverr rule checks for drafts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from ..config import FiverrConfig
from ..core.db import Database
from ..timeutil import iso, utcnow

KINDS = ("offer", "reply", "gig", "profile", "other")
PROFILE_KEY = "fiverr.profile"

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_URL = re.compile(r"\b(?:https?://|www\.)\S+", re.I)
_PHONE = re.compile(r"(?<![\w$])\+?\d[\d\s().-]{7,}\d")
_OFF_PLATFORM = re.compile(
    r"\b(whats\s?app|telegram|skype|discord|signal|wechat|viber|paypal|payoneer|venmo|zelle|"
    r"cash\s?app|bank\s+transfer|wire\s+transfer|wise\.com|crypto|bitcoin|usdt|"
    r"outside\s+(?:of\s+)?fiverr|off\s+fiverr|off[- ]platform|my\s+email|email\s+me|call\s+me)\b", re.I)
_REVIEW = re.compile(r"\b(5|five)[- ]?stars?\b|\b(positive|good|great)\s+review\b|\bleave\s+(?:me\s+)?a\s+review\b",
                     re.I)


@dataclass
class DraftCheck:
    blocking: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.blocking


def check_draft(kind: str, title: str, body: str, cfg: FiverrConfig) -> DraftCheck:
    """Fiverr keeps contact and payment on the platform. Anything that moves
    them off Fiverr blocks the draft; softer issues are warnings."""
    result = DraftCheck()
    text = f"{title}\n{body}"
    if _EMAIL.search(text):
        result.blocking.append("contains an email address")
    for url in _URL.findall(text):
        if "fiverr.com" not in url.lower():
            result.blocking.append(f"contains an outside link ({url[:60]})")
            break
    for match in _PHONE.findall(text):
        if sum(c.isdigit() for c in match) >= 9:
            result.blocking.append("contains what looks like a phone number")
            break
    off = _OFF_PLATFORM.search(text)
    if off:
        result.blocking.append(f"mentions contact or payment outside Fiverr (\"{off.group(0)}\")")
    if _REVIEW.search(text):
        result.warnings.append("mentions reviews or star ratings; never ask for or trade reviews")
    if kind == "gig":
        if len(title) > cfg.gig_title_max:
            result.warnings.append(f"gig title is {len(title)} characters (limit {cfg.gig_title_max})")
        if len(body) > cfg.gig_description_max:
            result.warnings.append(f"gig description is {len(body)} characters (limit {cfg.gig_description_max})")
    if kind == "profile" and len(body) > cfg.profile_description_max:
        result.warnings.append(f"profile text is {len(body)} characters (limit {cfg.profile_description_max})")
    if kind in ("offer", "reply") and len(body) > cfg.message_max:
        result.warnings.append(f"message is {len(body)} characters; consider shortening (soft limit {cfg.message_max})")
    return result


@dataclass
class Draft:
    id: int
    channel: str
    kind: str
    title: str
    recipient: str
    body: str
    status: str
    task_id: int | None
    created_at: str
    updated_at: str
    job_id: int | None = None

    @classmethod
    def from_row(cls, row) -> "Draft":
        return cls(**dict(row))


class DraftStore:
    def __init__(self, db: Database, now: Callable[[], datetime] = utcnow) -> None:
        self.db = db
        self._now = now

    def add(self, kind: str, title: str, body: str, *, recipient: str = "",
            task_id: int | None = None, channel: str = "fiverr", job_id: int | None = None,
            kinds: tuple[str, ...] = KINDS) -> Draft:
        if kind not in kinds:
            kind = "other"
        if not body.strip():
            raise ValueError("A draft cannot be empty.")
        now = iso(self._now())
        cur = self.db.execute(
            "INSERT INTO drafts (channel, kind, title, recipient, body, task_id, job_id, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (channel, kind, (title.strip() or kind.title())[:200], recipient.strip()[:100], body.strip(),
             task_id, job_id, now, now))
        return self.get(cur.lastrowid)

    def get(self, draft_id: int) -> Draft | None:
        row = self.db.query_one("SELECT * FROM drafts WHERE id = ?", (draft_id,))
        return Draft.from_row(row) if row else None

    def recent(self, limit: int = 10, channel: str = "fiverr", job_id: int | None = None) -> list[Draft]:
        if job_id is not None:
            rows = self.db.query("SELECT * FROM drafts WHERE channel = ? AND job_id = ? ORDER BY id DESC LIMIT ?",
                                 (channel, job_id, limit))
        else:
            rows = self.db.query("SELECT * FROM drafts WHERE channel = ? ORDER BY id DESC LIMIT ?", (channel, limit))
        return [Draft.from_row(r) for r in rows]

    def set_status(self, draft_id: int, status: str) -> Draft:
        """Your own bookkeeping: 'sent' means YOU sent it. JARVIS never sends."""
        if status not in ("draft", "sent", "discarded"):
            raise ValueError("status must be draft, sent or discarded")
        if self.get(draft_id) is None:
            raise ValueError(f"Draft #{draft_id} not found.")
        self.db.execute("UPDATE drafts SET status = ?, updated_at = ? WHERE id = ?",
                        (status, iso(self._now()), draft_id))
        return self.get(draft_id)

    # ---- seller profile (what the agent may say about you) -------------------
    def profile(self) -> str:
        row = self.db.query_one("SELECT value FROM kv WHERE key = ?", (PROFILE_KEY,))
        return row["value"] if row else ""

    def set_profile(self, text: str) -> None:
        self.db.execute(
            "INSERT INTO kv (key, value, updated_at) VALUES (?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (PROFILE_KEY, text.strip(), iso(self._now())))
