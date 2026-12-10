"""How the system talks to the owner. Telegram in production, a fake in tests."""

from __future__ import annotations

from typing import Protocol

Buttons = list[tuple[str, str]]  # (label, callback data)


class Notifier(Protocol):
    async def send(self, text: str, *, buttons: Buttons | None = None) -> int | None:
        """Send a message to the owner. Returns the message ID if known."""
        ...


def split_message(text: str, limit: int) -> list[str]:
    """Split long text into chunks under `limit`, preferring line breaks."""
    text = text.strip() or "(empty)"
    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip("\n")
    chunks.append(text)
    return chunks
