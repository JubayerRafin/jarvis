"""Calendar providers. The local calendar (SQLite) is the default and the
fallback. Other providers, such as Google Calendar, implement the same
interface and are added only as approved plug-ins."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Callable, Protocol

from ..core.db import Database
from ..timeutil import iso, parse_iso, utcnow

EVENT_KINDS = ("event", "deadline")
CATEGORIES = ("project", "paper", "fiverr", "internship", "study", "personal", "other")
DEFAULT_EVENT_LENGTH = timedelta(hours=1)


class CalendarError(Exception):
    pass


@dataclass
class Event:
    id: int
    title: str
    kind: str
    category: str
    start_at: str
    end_at: str | None
    all_day: bool
    location: str
    notes: str
    reminder_minutes: int | None
    status: str
    source: str
    external_id: str | None
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row) -> "Event":
        data = dict(row)
        data["all_day"] = bool(data["all_day"])
        return cls(**data)

    @property
    def start(self) -> datetime:
        return parse_iso(self.start_at)

    @property
    def end(self) -> datetime:
        return parse_iso(self.end_at) if self.end_at else self.start


class CalendarProvider(Protocol):
    source: str

    def add(self, title: str, start: datetime, **fields) -> Event: ...
    def get(self, event_id: int) -> Event | None: ...
    def between(self, start: datetime, end: datetime) -> list[Event]: ...
    def conflicts(self, start: datetime, end: datetime, exclude_id: int | None = None) -> list[Event]: ...
    def move(self, event_id: int, start: datetime, end: datetime | None = None) -> Event: ...
    def cancel(self, event_id: int) -> Event: ...


class LocalCalendar:
    source = "local"

    def __init__(self, db: Database, tz: tzinfo, now: Callable[[], datetime] = utcnow) -> None:
        self.db = db
        self.tz = tz
        self._now = now

    def add(self, title: str, start: datetime, *, end: datetime | None = None, all_day: bool = False,
            kind: str = "event", category: str = "other", location: str = "", notes: str = "",
            reminder_minutes: int | None = None) -> Event:
        if kind not in EVENT_KINDS:
            raise CalendarError(f"kind must be one of {EVENT_KINDS}")
        if category not in CATEGORIES:
            category = "other"
        if not title.strip():
            raise CalendarError("an event needs a title")
        if kind == "event" and not all_day and end is None:
            end = start + DEFAULT_EVENT_LENGTH
        if end is not None and end <= start:
            raise CalendarError("the end must be after the start")
        now = iso(self._now())
        cur = self.db.execute(
            "INSERT INTO events (title, kind, category, start_at, end_at, all_day, location, notes,"
            " reminder_minutes, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (title.strip()[:200], kind, category, iso(start), iso(end) if end else None, int(all_day),
             location.strip(), notes.strip(), reminder_minutes, now, now),
        )
        return self.get(cur.lastrowid)

    def get(self, event_id: int) -> Event | None:
        row = self.db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
        return Event.from_row(row) if row else None

    def require(self, event_id: int) -> Event:
        event = self.get(event_id)
        if event is None or event.status != "active":
            raise CalendarError(f"Event #{event_id} not found")
        return event

    def between(self, start: datetime, end: datetime) -> list[Event]:
        """Active events and deadlines that touch [start, end)."""
        rows = self.db.query(
            "SELECT * FROM events WHERE status = 'active' AND start_at < ?"
            " AND COALESCE(end_at, start_at) >= ? ORDER BY start_at, id",
            (iso(end), iso(start)),
        )
        return [Event.from_row(r) for r in rows]

    def day(self, local_date) -> list[Event]:
        start = datetime.combine(local_date, datetime.min.time(), tzinfo=self.tz)
        return self.between(start, start + timedelta(days=1))

    def conflicts(self, start: datetime, end: datetime, exclude_id: int | None = None) -> list[Event]:
        """Timed events that overlap [start, end). Deadlines and all-day items never conflict."""
        rows = self.db.query(
            "SELECT * FROM events WHERE status = 'active' AND kind = 'event' AND all_day = 0"
            " AND start_at < ? AND end_at > ? AND id != ? ORDER BY start_at",
            (iso(end), iso(start), exclude_id or 0),
        )
        return [Event.from_row(r) for r in rows]

    def conflict_pairs(self, start: datetime, end: datetime) -> list[tuple[Event, Event]]:
        timed = [e for e in self.between(start, end) if e.kind == "event" and not e.all_day]
        pairs = []
        for i, a in enumerate(timed):
            for b in timed[i + 1:]:
                if a.start < b.end and b.start < a.end:
                    pairs.append((a, b))
        return pairs

    def move(self, event_id: int, start: datetime, end: datetime | None = None) -> Event:
        event = self.require(event_id)
        if end is None and event.end_at:
            end = start + (event.end - event.start)
        if end is not None and end <= start:
            raise CalendarError("the end must be after the start")
        self.db.execute("UPDATE events SET start_at = ?, end_at = ?, updated_at = ? WHERE id = ?",
                        (iso(start), iso(end) if end else None, iso(self._now()), event_id))
        return self.get(event_id)

    def cancel(self, event_id: int) -> Event:
        """Marks the event cancelled. The row is kept, so this can be undone in the database."""
        self.require(event_id)
        self.db.execute("UPDATE events SET status = 'cancelled', updated_at = ? WHERE id = ?",
                        (iso(self._now()), event_id))
        return self.get(event_id)
