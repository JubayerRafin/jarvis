"""Direct schedule commands from Telegram. None of them calls a model, so
they cost nothing. Moving or cancelling an event still asks for approval."""

from __future__ import annotations

import re

from ..core.scheduler import Job
from ..workers.base import WorkerContext
from .briefing import Briefing
from .calendar import CATEGORIES
from .service import ScheduleService
from .timeparse import FORMATS_HELP, fmt_local, parse_hhmm
from ..timeutil import iso

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME = re.compile(r"^\d{1,2}:\d{2}$")


class ScheduleCommands:
    def __init__(self, ctx: WorkerContext, schedule: ScheduleService, briefing: Briefing) -> None:
        self.ctx = ctx
        self.schedule = schedule
        self.briefing = briefing

    @staticmethod
    def _split_when(args: list[str]) -> tuple[str, list[str]]:
        if not args:
            raise ValueError(f"Give a time first: {FORMATS_HELP}")
        if len(args) >= 2 and _DATE.match(args[0]) and _TIME.match(args[1]):
            return f"{args[0]} {args[1]}", args[2:]
        return args[0], args[1:]

    def today(self) -> str:
        return self.briefing.text()

    def agenda(self, days_text: str = "") -> str:
        days = int(days_text) if days_text.strip().isdigit() else 7
        days = max(1, min(days, 60))
        events = self.schedule.agenda(days)
        if not events:
            return f"Nothing in the next {days} days."
        return f"📅 Next {days} days:\n" + "\n".join(self.schedule.fmt_event(e) for e in events)

    def add_event(self, args: list[str], kind: str = "event") -> str:
        when, rest = self._split_when(args)
        category = "other"
        if rest and rest[0].lower() in CATEGORIES:
            category, rest = rest[0].lower(), rest[1:]
        title = " ".join(rest).strip()
        if not title:
            return f"Usage: /{kind} <{FORMATS_HELP}> [category] <title>"
        event, conflicts = self.schedule.add_event(title, when, kind=kind, category=category)
        out = f"📅 Added {self.schedule.fmt_event(event)}"
        if conflicts:
            out += "\n⚠️ Overlaps: " + "; ".join(self.schedule.fmt_event(c) for c in conflicts)
        return out

    def remind(self, args: list[str]) -> str:
        when, rest = self._split_when(args)
        job = self.schedule.add_reminder(when, " ".join(rest))
        return f"⏰ Reminder #{job.id} set for {fmt_local(job.run_at_dt, self.schedule.tz)}."

    def _fmt_job(self, job: Job) -> str:
        return f"#{job.id} {fmt_local(job.run_at_dt, self.schedule.tz)} {job.payload.get('text', '')}"

    def reminders(self) -> str:
        jobs = self.schedule.reminders()
        return "\n".join(self._fmt_job(j) for j in jobs) if jobs else "No reminders set."

    def unremind(self, job_id: int) -> str:
        job = self.schedule.scheduler.get(job_id)
        if job is None or job.kind != "reminder":
            return f"Reminder #{job_id} not found."
        return (f"Reminder #{job_id} cancelled." if self.schedule.scheduler.cancel(job_id)
                else f"Reminder #{job_id} is not pending.")

    async def briefing_setting(self, arg: str = "") -> str:
        scheduler = self.schedule.scheduler
        arg = arg.strip().lower()
        if arg == "now":
            return await self.briefing.compose(self.schedule.cfg.briefing_uses_model)
        if arg == "off":
            for job in scheduler.pending("briefing"):
                scheduler.cancel(job.id)
            return "Morning briefing turned off. Turn it on with /briefing 08:00."
        if arg:
            hour, minute = parse_hhmm(arg)
            job = scheduler.set_daily("briefing", hour, minute)
            return f"Morning briefing set for {hour:02d}:{minute:02d}. Next: {fmt_local(job.run_at_dt, self.schedule.tz)}."
        jobs = scheduler.pending("briefing")
        if not jobs:
            return "Morning briefing is off. Turn it on with /briefing 08:00."
        return f"Next briefing: {fmt_local(jobs[0].run_at_dt, self.schedule.tz)}. Change with /briefing HH:MM or /briefing off."

    async def move_event(self, args: list[str]) -> str:
        if not args or not args[0].isdigit():
            return f"Usage: /move_event <id> <{FORMATS_HELP}>"
        event = self.schedule.calendar.require(int(args[0]))
        when, _ = self._split_when(args[1:])
        start, _ = self.schedule.parse(when)
        await self.ctx.request_approval(
            "calendar.move_event", {"event_id": event.id, "start": iso(start), "end": ""},
            summary=f"Move {self.schedule.fmt_event(event)} to {fmt_local(start, self.schedule.tz)}.",
            requested_by="boss")
        return "Waiting for your approval."

    async def cancel_event(self, event_id: int) -> str:
        event = self.schedule.calendar.require(event_id)
        await self.ctx.request_approval(
            "calendar.cancel_event", {"event_id": event.id},
            summary=f"Cancel {self.schedule.fmt_event(event)}.", requested_by="boss")
        return "Waiting for your approval."
