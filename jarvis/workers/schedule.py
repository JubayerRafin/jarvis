"""Schedule worker: manages the local calendar, deadlines and reminders.

Adding events and reminders is direct. Moving or cancelling an event always
asks the owner first. The local calendar cannot invite people."""

from __future__ import annotations

from datetime import timedelta

from ..core.queue import Task
from ..schedule.calendar import CATEGORIES, CalendarError
from ..schedule.service import ScheduleService
from ..schedule.timeparse import FORMATS_HELP, TimeParseError, fmt_local
from ..timeutil import iso
from .base import WorkerContext
from .tooling import ExtraTool, ToolWorker, tool_def

TIME = {"type": "string", "description": f"Local time: {FORMATS_HELP}"}
USER_ERRORS = (TimeParseError, CalendarError, ValueError)


class ScheduleWorker(ToolWorker):
    name = "schedule"
    description = ("Calendar events, deadlines, reminders, daily plans and schedule conflicts "
                   "(project, paper, Fiverr and internship dates).")
    instructions = """Your job: manage {owner}'s schedule in the local calendar. All times are {tz} local time. Write exact times as YYYY-MM-DD HH:MM (24-hour) and all-day items as YYYY-MM-DD. Work out dates such as "tomorrow" or "next Friday" from Now below.
- Add events and deadlines with add_event. If the result reports a conflict, tell {owner}.
- Moving or cancelling an event needs {owner}'s approval: move_event and cancel_event ask for it. Never say it is done; say it is waiting for approval.
- The local calendar cannot invite other people. If asked to, say so.
- Use add_reminder for one-off reminders. Event reminders are added automatically.
- Answer in a few short lines."""

    def __init__(self, service: ScheduleService) -> None:
        self.service = service

    def extra_tools(self, ctx: WorkerContext) -> list[ExtraTool]:
        svc = self.service

        async def list_events(args: dict, task: Task, ctx: WorkerContext):
            days = max(1, min(int(args.get("days") or 7), 60))
            try:
                start, _ = svc.parse(str(args.get("from_date") or svc.local_now().date().isoformat()))
            except USER_ERRORS as exc:
                return str(exc), True
            events = svc.calendar.between(start, start + timedelta(days=days))
            return ("\n".join(svc.fmt_event(e) for e in events) or "No events in that range."), False

        async def add_event(args: dict, task: Task, ctx: WorkerContext):
            reminder = args.get("reminder_minutes")
            try:
                event, conflicts = svc.add_event(
                    str(args.get("title", "")), str(args.get("start", "")), str(args.get("end") or ""),
                    kind=str(args.get("kind") or "event"), category=str(args.get("category") or "other"),
                    location=str(args.get("location") or ""), notes=str(args.get("notes") or ""),
                    reminder_minutes=int(reminder) if reminder is not None else None)
            except USER_ERRORS as exc:
                return f"Not added: {exc}", True
            out = f"Added {svc.fmt_event(event)}."
            if conflicts:
                out += " Conflicts with: " + "; ".join(svc.fmt_event(c) for c in conflicts)
            return out, False

        async def find_conflicts(args: dict, task: Task, ctx: WorkerContext):
            try:
                start, _ = svc.parse(str(args.get("start", "")))
                end, _ = svc.parse(str(args.get("end", "")))
            except USER_ERRORS as exc:
                return str(exc), True
            hits = svc.calendar.conflicts(start, end)
            return ("\n".join(svc.fmt_event(e) for e in hits) or "No conflicts."), False

        async def move_event(args: dict, task: Task, ctx: WorkerContext):
            try:
                event = svc.calendar.require(int(args.get("event_id", 0)))
                start, _ = svc.parse(str(args.get("new_start", "")))
                end = svc.parse(str(args["new_end"]))[0] if args.get("new_end") else None
            except USER_ERRORS as exc:
                return f"Cannot move: {exc}", True
            res = await ctx.request_approval(
                "calendar.move_event",
                {"event_id": event.id, "start": iso(start), "end": iso(end) if end else ""},
                summary=f"Move {svc.fmt_event(event)} to {fmt_local(start, svc.tz)}.",
                requested_by=self.name, task_id=task.id)
            return f"Approval #{res.approval.id} requested. The event is not moved yet.", False

        async def cancel_event(args: dict, task: Task, ctx: WorkerContext):
            try:
                event = svc.calendar.require(int(args.get("event_id", 0)))
            except USER_ERRORS as exc:
                return f"Cannot cancel: {exc}", True
            res = await ctx.request_approval(
                "calendar.cancel_event", {"event_id": event.id},
                summary=f"Cancel {svc.fmt_event(event)}.", requested_by=self.name, task_id=task.id)
            return f"Approval #{res.approval.id} requested. The event is not cancelled yet.", False

        async def add_reminder(args: dict, task: Task, ctx: WorkerContext):
            try:
                job = svc.add_reminder(str(args.get("when", "")), str(args.get("text", "")))
            except USER_ERRORS as exc:
                return f"Not set: {exc}", True
            return f"Reminder #{job.id} set for {fmt_local(job.run_at_dt, svc.tz)}.", False

        kinds = {"type": "string", "enum": ["event", "deadline"]}
        return [
            ExtraTool(tool_def("list_events", "List calendar events and deadlines.",
                               {"from_date": {"type": "string", "description": "YYYY-MM-DD"},
                                "days": {"type": "integer"}}, ["from_date", "days"]), list_events),
            ExtraTool(tool_def("add_event", "Add an event or a deadline to the calendar.", {
                "title": {"type": "string"}, "start": TIME,
                "end": {"type": "string", "description": "Optional end time; empty for none"},
                "kind": kinds, "category": {"type": "string", "enum": list(CATEGORIES)},
                "location": {"type": "string"}, "notes": {"type": "string"},
                "reminder_minutes": {"type": "integer", "description": "Minutes before; omit for the default"}},
                ["title", "start", "kind", "category"]), add_event),
            ExtraTool(tool_def("find_conflicts", "Find events that overlap a time range.",
                               {"start": TIME, "end": TIME}, ["start", "end"]), find_conflicts),
            ExtraTool(tool_def("move_event", "Ask the owner to approve moving an event.",
                               {"event_id": {"type": "integer"}, "new_start": TIME,
                                "new_end": {"type": "string", "description": "Optional; keeps the length if empty"}},
                               ["event_id", "new_start"]), move_event),
            ExtraTool(tool_def("cancel_event", "Ask the owner to approve cancelling an event.",
                               {"event_id": {"type": "integer"}}, ["event_id"]), cancel_event),
            ExtraTool(tool_def("add_reminder", "Set a one-off reminder.",
                               {"when": TIME, "text": {"type": "string"}}, ["when", "text"]), add_reminder),
        ]
