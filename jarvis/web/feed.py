"""Records every message JARVIS sends the owner, so the web dashboard shows the
same conversation as Telegram, then forwards it to Telegram."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Callable

from ..boss.notifier import Buttons, Notifier
from ..core.db import Database
from ..timeutil import iso, utcnow


class FeedNotifier:
    def __init__(self, db: Database, inner: Notifier | None, now: Callable[[], datetime] = utcnow) -> None:
        self.db = db
        self.inner = inner
        self._now = now

    async def send(self, text: str, *, buttons: Buttons | None = None) -> int | None:
        cur = self.db.execute("INSERT INTO feed (text, buttons, created_at) VALUES (?,?,?)",
                              (text, json.dumps(buttons or []), iso(self._now())))
        message_id = await self.inner.send(text, buttons=buttons) if self.inner is not None else None
        if message_id is not None:
            self.db.execute("UPDATE feed SET telegram_id = ? WHERE id = ?", (message_id, cur.lastrowid))
        return message_id

    def recent(self, after: int = 0, limit: int = 60) -> list[dict]:
        rows = self.db.query("SELECT * FROM feed WHERE id > ? ORDER BY id DESC LIMIT ?", (after, limit))
        return [{"id": r["id"], "text": r["text"], "buttons": json.loads(r["buttons"]),
                 "telegram_id": r["telegram_id"], "at": r["created_at"]} for r in reversed(rows)]

    def __getattr__(self, name: str):
        # Anything else (e.g. a test notifier's helpers) comes from the wrapped notifier.
        return getattr(self.inner, name)
