"""Schedule service: the one place that changes the calendar and reminders.
Used by the schedule worker, Telegram commands, approvals and the briefing."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Callable

from ..config import Settings
from ..core.queue import Task, TaskQueue
from ..core.scheduler import Job, Scheduler
from ..timeutil import utcnow
from .calendar import Event, LocalCalendar
from .timeparse import fmt_local, parse_local

LATE_NOTE_AFTER = timedelta(minutes=5)


class ScheduleService:
    def __init__(self, settings: Settings, calendar: LocalCalendar, scheduler: Scheduler,
                 queue: TaskQueue, now: Callable[[], datetime] = utcnow) -> None:
        self.settings = settings
        self.cfg = settings.schedule
        self.calendar = calendar
        self.scheduler = scheduler
        self.queue = queue
        self._now = now

    @property
    def tz(self):
        return self.settings.tz

    def parse(self, text: str) -> tuple[datetime, bool]:
        return parse_local(text, self.tz, self._now())

    def local_now(self) -> datetime:
        return self._now().astimezone(self.tz)

    def today_start(self) -> datetime:
        return datetime.combine(self.local_now().date(), time(0, 0), tzinfo=self.tz)

    # ---- formatting -------------------------------------------------------
    def fmt_event(self, e: Event) -> str:
        if e.all_day:
            when = fmt_local(e.start, self.tz, all_day=True)
        else:
            when = fmt_local(e.start, self.tz)
            if e.kind == "event" and e.end_at:
                when += "–" + fmt_local(e.end, self.tz, with_date=False)
        mark = "⏳ " if e.kind == "deadline" else ""
        where = f" @ {e.location}" if e.location else ""
        return f"#{e.id} {when} {mark}{e.title} [{e.category}]{where}"

    # ---- events -----------------------------------------------------------
    def add_event(self, title: str, start_text: str, end_text: str = "", *, kind: str = "event",
                  category: str = "other", location: str = "", notes: str = "",
                  reminder_minutes: int | None = None) -> tuple[Event, list[Event]]:
        start, all_day = self.parse(start_text)
        end = self.parse(end_text)[0] if end_text.strip() else None
        if reminder_minutes is None:
            reminder_minutes = self.cfg.event_reminder_minutes if kind == "event" and not all_day else 0
        event = self.calendar.add(title, start, end=end, all_day=all_day, kind=kind, category=category,
                                  location=location, notes=notes,
                                  reminder_minutes=reminder_minutes or None)
        self._schedule_reminder(event)
        conflicts = ([] if kind != "event" or all_day
                     else self.calendar.conflicts(event.start, event.end, exclude_id=event.id))
        return event, conflicts

    def move_event(self, event_id: int, start: datetime, end: datetime | None = None) -> Event:
        event = self.calendar.move(event_id, start, end)
        self._schedule_reminder(event)
        return event

    def cancel_event(self, event_id: int) -> Event:
        event = self.calendar.cancel(event_id)
        self.scheduler.cancel_for_event(event_id)
        return event

    def _schedule_reminder(self, event: Event) -> None:
        self.scheduler.cancel_for_event(event.id)
        if event.reminder_minutes and event.status == "active":
            at = event.start - timedelta(minutes=event.reminder_minutes)
            if at > self._now():
                self.scheduler.add("reminder", at, {"text": event.title, "event_id": event.id},
                                   event_id=event.id)

    def agenda(self, days: int = 7) -> list[Event]:
        start = self.today_start()
        return self.calendar.between(start, start + timedelta(days=days))

    def conflicts_in(self, days: int = 1) -> list[tuple[Event, Event]]:
        start = self.today_start()
        return self.calendar.conflict_pairs(start, start + timedelta(days=days))

    def task_deadlines(self, days: int) -> list[Task]:
        until = (self.local_now().date() + timedelta(days=days)).isoformat()
        return self.queue.with_deadlines(until)

    # ---- reminders --------------------------------------------------------
    def add_reminder(self, when_text: str, text: str) -> Job:
        at, all_day = self.parse(when_text)
        if all_day:  # a date without a time: remind at 09:00 that day
            at = at + timedelta(hours=9)
        if at <= self._now():
            raise ValueError("That time has already passed.")
        if not text.strip():
            raise ValueError("What should I remind you about?")
        return self.scheduler.add("reminder", at, {"text": text.strip()[:500]})

    def reminders(self) -> list[Job]:
        return self.scheduler.pending("reminder")

    def reminder_text(self, job: Job, late: timedelta) -> str:
        text = job.payload.get("text", "Reminder")
        event_id = job.payload.get("event_id")
        event = self.calendar.get(event_id) if event_id else None
        if event is not None and event.status == "active":
            minutes = max(0, int((event.start - self._now()).total_seconds() // 60))
            where = f" @ {event.location}" if event.location else ""
            line = f"⏰ {fmt_local(event.start, self.tz, with_date=False)} {event.title}{where} (in {minutes} min)"
        else:
            line = f"⏰ {text}"
        if late > LATE_NOTE_AFTER:
            line += "\n(late: the bot was offline)"
        return line
