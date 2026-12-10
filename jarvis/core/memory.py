"""Durable memory: notes on projects, decisions, preferences and past tasks,
searchable with SQLite full-text search (no embeddings, no extra cost)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from ..timeutil import iso, utcnow
from .db import Database

NOTE_KINDS = ("project", "decision", "preference", "task", "fact")
_WORD = re.compile(r"\w+", re.UNICODE)


@dataclass
class Note:
    id: int
    kind: str
    title: str
    body: str
    tags: str
    source_task_id: int | None
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row) -> "Note":
        return cls(**{k: row[k] for k in cls.__dataclass_fields__})


class Memory:
    def __init__(self, db: Database, now: Callable[[], datetime] = utcnow) -> None:
        self.db = db
        self._now = now

    def add(self, kind: str, title: str, body: str, tags: str = "",
            source_task_id: int | None = None) -> Note:
        if kind not in NOTE_KINDS:
            raise ValueError(f"note kind must be one of {NOTE_KINDS}")
        now = iso(self._now())
        cur = self.db.execute(
            "INSERT INTO notes (kind, title, body, tags, source_task_id, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (kind, title.strip()[:200] or "Untitled", body.strip(), tags.strip(),
             source_task_id, now, now),
        )
        return self.get(cur.lastrowid)

    def get(self, note_id: int) -> Note | None:
        row = self.db.query_one("SELECT * FROM notes WHERE id = ?", (note_id,))
        return Note.from_row(row) if row else None

    def delete(self, note_id: int) -> bool:
        """Irreversible. Call only through the approval gate."""
        return self.db.execute("DELETE FROM notes WHERE id = ?", (note_id,)).rowcount == 1

    def recent(self, limit: int = 10, kind: str | None = None) -> list[Note]:
        if kind:
            rows = self.db.query("SELECT * FROM notes WHERE kind = ? ORDER BY id DESC LIMIT ?", (kind, limit))
        else:
            rows = self.db.query("SELECT * FROM notes ORDER BY id DESC LIMIT ?", (limit,))
        return [Note.from_row(r) for r in rows]

    def search(self, query: str, limit: int = 5) -> list[Note]:
        words = [w for w in _WORD.findall(query.lower()) if len(w) > 1][:12]
        if not words:
            return []
        fts_query = " OR ".join(f'"{w}"' for w in words)
        rows = self.db.query(
            "SELECT n.* FROM notes_fts JOIN notes n ON n.id = notes_fts.rowid"
            " WHERE notes_fts MATCH ? ORDER BY bm25(notes_fts) LIMIT ?",
            (fts_query, limit),
        )
        return [Note.from_row(r) for r in rows]

    def context_for(self, query: str, limit: int = 5, max_chars: int = 2500) -> str:
        """Relevant notes formatted for a prompt, trimmed to a size limit."""
        lines: list[str] = []
        used = 0
        for note in self.search(query, limit):
            line = f"- [{note.kind} #{note.id}] {note.title}: {note.body}"
            if used + len(line) > max_chars:
                line = line[: max(0, max_chars - used)]
            if line:
                lines.append(line)
                used += len(line)
            if used >= max_chars:
                break
        return "\n".join(lines)
