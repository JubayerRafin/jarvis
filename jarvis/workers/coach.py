"""Coach worker (study and internship prep plug-in): interview prep packs,
practice interviews one question at a time, and study plans placed in the
calendar. Uses only facts from the master CV and career profile.
Off until /plugin_approve prep read."""

from __future__ import annotations

from ..applications.helper import ApplicationHelper
from ..core.queue import Task
from ..plugins.registry import PluginManifest
from ..schedule.calendar import CalendarError
from ..schedule.service import ScheduleService
from ..schedule.timeparse import TimeParseError
from .base import WorkerContext
from .tooling import ExtraTool, ToolWorker, tool_def


def manifest() -> PluginManifest:
    return PluginManifest(name="prep", description="Interview prep, practice interviews and study plans.")


class CoachWorker(ToolWorker):
    name = "coach"
    description = ("Study and internship prep: interview prep packs, practice interviews, study plans with "
                   "sessions in the calendar.")
    max_turns = 12
    instructions = """Your job: help {owner} prepare for internships, interviews and exams.
- If the tools say prep is off, tell {owner} to send /plugin_approve prep read and stop.
- Read master_cv and career_profile, and job_details when a job id is given. Use only facts from them about {owner}; never invent experience.
- Prep pack: likely technical questions for this role, behavioral questions, a short answer outline for each built from {owner}'s real experience (STAR for behavioral), topics to revise, and 3 good questions to ask the interviewer. Save it with save_prep_pack.
- Practice interview: ask ONE question at a time with ask_user and stop. When the task text already contains earlier questions and answers, first give brief, honest feedback on the latest answer (what was strong, what to add), then ask the next question with ask_user. After the number of questions asked for (5 if not stated), give a short summary with the 2-3 things to work on, and do not ask again.
- Study plan: a realistic weekly plan toward the goal, then add each session with add_study_session (local time, YYYY-MM-DD HH:MM). Avoid times that clash with existing events (list_week shows them). At most 20 sessions per plan.
- Keep messages short and practical."""

    def __init__(self, helper: ApplicationHelper, schedule: ScheduleService) -> None:
        self.helper = helper
        self.schedule = schedule

    def extra_tools(self, ctx: WorkerContext) -> list[ExtraTool]:
        helper, schedule = self.helper, self.schedule
        added = {"count": 0}

        def off():
            if not ctx.plugins.is_approved("prep", "read"):
                return "Prep is off. The owner can turn it on with /plugin_approve prep read.", True
            return None

        async def master_cv(args: dict, task: Task, ctx: WorkerContext):
            return off() or ((helper.master_cv() or "No master CV saved (the owner can add one with /cv)."), False)

        async def profile(args: dict, task: Task, ctx: WorkerContext):
            return off() or ((helper.tracker.profile() or "No career profile saved."), False)

        async def job_details(args: dict, task: Task, ctx: WorkerContext):
            if off():
                return off()
            job = helper.tracker.store.get(int(args.get("job_id", 0)))
            return (helper.tracker.detail(job.id), False) if job else ("Job not found.", True)

        async def save_pack(args: dict, task: Task, ctx: WorkerContext):
            if off():
                return off()
            title, body = str(args.get("title", "Prep pack")), str(args.get("body", ""))
            if not body.strip():
                return "The prep pack is empty.", True
            note = ctx.memory.add("project", title, body, tags="prep", source_task_id=task.id)
            await ctx.notifier.send(f"🎯 {title} (saved as note #{note.id}, find it later with /search)")
            await ctx.notifier.send(body)
            return f"Saved as note #{note.id} and sent to the owner.", False

        async def list_week(args: dict, task: Task, ctx: WorkerContext):
            if off():
                return off()
            events = schedule.agenda(14)
            return ("\n".join(schedule.fmt_event(e) for e in events) or "Nothing scheduled in the next 14 days."), False

        async def add_session(args: dict, task: Task, ctx: WorkerContext):
            if off():
                return off()
            if added["count"] >= 20:
                return "The plan already has 20 sessions; stop adding.", True
            try:
                event, conflicts = schedule.add_event(f"Study: {args.get('title', 'session')}", str(args.get("start", "")),
                                                      str(args.get("end") or ""), category="study",
                                                      notes=str(args.get("notes") or ""))
            except (TimeParseError, CalendarError, ValueError) as exc:
                return f"Not added: {exc}", True
            added["count"] += 1
            out = f"Added {schedule.fmt_event(event)}."
            if conflicts:
                out += " It overlaps: " + "; ".join(schedule.fmt_event(c) for c in conflicts) + ". Consider another time."
            return out, False

        time_field = {"type": "string", "description": "YYYY-MM-DD HH:MM local time"}
        return [
            ExtraTool(tool_def("master_cv", "Get the owner's master CV.", {}, []), master_cv),
            ExtraTool(tool_def("career_profile", "Get the owner's career profile.", {}, []), profile),
            ExtraTool(tool_def("job_details", "Get a tracked job's details.", {"job_id": {"type": "integer"}},
                               ["job_id"]), job_details),
            ExtraTool(tool_def("save_prep_pack", "Save a prep pack as a note and send it to the owner.",
                               {"title": {"type": "string"}, "body": {"type": "string"}}, ["title", "body"]), save_pack),
            ExtraTool(tool_def("list_week", "List calendar events for the next 14 days.", {}, []), list_week),
            ExtraTool(tool_def("add_study_session", "Add a study session to the calendar.",
                               {"title": {"type": "string"}, "start": time_field,
                                "end": {"type": "string", "description": "Optional end time"},
                                "notes": {"type": "string"}}, ["title", "start"]), add_session),
        ]
