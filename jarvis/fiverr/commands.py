"""Fiverr commands from Telegram. Free (no model). Nothing here contacts Fiverr."""

from __future__ import annotations

from ..workers.base import WorkerContext
from .drafts import DraftStore


class FiverrCommands:
    def __init__(self, ctx: WorkerContext, drafts: DraftStore) -> None:
        self.ctx = ctx
        self.drafts = drafts

    def profile(self, text: str = "") -> str:
        if text.strip():
            self.drafts.set_profile(text)
            return "Saved your Fiverr profile. Drafts will use only what it and your notes say."
        current = self.drafts.profile()
        return current or ("No profile yet. Save one with /fiverr_profile followed by your skills, services, "
                           "prices, delivery times and preferred tone.")

    def list(self) -> str:
        drafts = self.drafts.recent(10)
        if not drafts:
            return "No drafts yet. Paste a buyer message or request and ask for a draft."
        return "\n".join(f"#{d.id} [{d.kind} · {d.status}] {d.title}" + (f" · {d.recipient}" if d.recipient else "")
                         for d in drafts) + "\nShow one with /draft <id>."

    async def show(self, draft_id: int) -> str:
        draft = self.drafts.get(draft_id)
        if draft is None:
            return f"Draft #{draft_id} not found."
        await self.ctx.notifier.send(draft.body)   # its own message, easy to copy
        return f"Draft #{draft.id} ({draft.kind}, {draft.status}) is above. Copy it and send it yourself."

    def mark(self, draft_id: int, status: str) -> str:
        draft = self.drafts.set_status(draft_id, status)
        return f"Draft #{draft.id} marked {draft.status}."
