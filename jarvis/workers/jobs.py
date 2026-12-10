"""Jobs worker: reads a posting (pasted text, or a link when web access is
approved), checks the fit against the owner's career profile, and tracks it.
It never applies, sends or submits anything."""

from __future__ import annotations

from ..core.queue import Task
from ..jobs.store import KINDS, STATUSES
from ..jobs.tracker import JobTracker
from .base import WorkerContext
from .tooling import ExtraTool, ToolWorker, tool_def


class JobsWorker(ToolWorker):
    name = "jobs"
    description = ("Job and internship tracking: save postings from pasted text or links, check fit against the "
                   "owner's career profile, deadlines, and application status updates.")
    instructions = """Your job: track jobs and internships for {owner}. You never apply, send or submit anything.
- If the tracker is off, the tools say so: tell {owner} to send /plugin_approve jobs read and stop.
- For a pasted posting: read it (if it is only a link and web_fetch is available, open the link; if not, ask {owner} to paste the text). Then call career_profile, and save it with job_save: company, role, link, location, kind, deadline (YYYY-MM-DD, only if the posting states one), a fit score 1-5 against the profile, and a one-line fit reason naming the strongest match and the biggest gap.
- Never invent a deadline, requirement or company detail that is not in the posting.
- For status updates ("I applied to X", "rejected by Y"), find the job with job_list and use job_set_status.
- Answer in 2-4 short lines."""

    def __init__(self, tracker: JobTracker) -> None:
        self.tracker = tracker

    def extra_tools(self, ctx: WorkerContext) -> list[ExtraTool]:
        tracker = self.tracker

        def off():
            problem = tracker.enabled_problem()
            return (problem, True) if problem else None

        async def profile(args: dict, task: Task, ctx: WorkerContext):
            return off() or ((tracker.profile() or "No career profile saved yet. Rate fit as unknown (3) and tell "
                              "the owner to save one with /career_profile."), False)

        async def save(args: dict, task: Task, ctx: WorkerContext):
            if off():
                return off()
            job, new = tracker.save(
                str(args.get("company", "")), str(args.get("role", "")), url=str(args.get("url") or ""),
                location=str(args.get("location") or ""), kind=str(args.get("kind") or "internship"),
                deadline=str(args.get("deadline") or "") or None, fit_score=args.get("fit"),
                fit_reason=str(args.get("fit_reason") or ""), notes=str(args.get("notes") or ""),
                source=f"task #{task.id}")
            return (f"{'Saved' if new else 'Updated existing'} {tracker.line(job)}."
                    + (" Deadline reminders set." if job.deadline and job.event_id else "")), False

        async def listing(args: dict, task: Task, ctx: WorkerContext):
            if off():
                return off()
            return "\n".join(tracker.line(j) for j in tracker.store.list(limit=50)) or "No jobs tracked.", False

        async def set_status(args: dict, task: Task, ctx: WorkerContext):
            if off():
                return off()
            try:
                job = tracker.set_status(int(args.get("job_id", 0)), str(args.get("status", "")),
                                         str(args.get("note") or ""))
            except ValueError as exc:
                return str(exc), True
            return f"Updated {tracker.line(job)}.", False

        return [
            ExtraTool(tool_def("career_profile", "Get the owner's saved career profile.", {}, []), profile),
            ExtraTool(tool_def("job_save", "Track a job or internship posting (updates it if already tracked).", {
                "company": {"type": "string"}, "role": {"type": "string"},
                "url": {"type": "string", "description": "Posting link, or empty"},
                "location": {"type": "string"}, "kind": {"type": "string", "enum": list(KINDS)},
                "deadline": {"type": "string", "description": "YYYY-MM-DD only if stated, else empty"},
                "fit": {"type": "integer", "description": "1 (poor) to 5 (excellent)"},
                "fit_reason": {"type": "string"}, "notes": {"type": "string"}},
                ["company", "role", "url", "location", "kind", "deadline", "fit", "fit_reason"]), save),
            ExtraTool(tool_def("job_list", "List tracked jobs with their ids and status.", {}, []), listing),
            ExtraTool(tool_def("job_set_status", "Change a tracked job's status.", {
                "job_id": {"type": "integer"}, "status": {"type": "string", "enum": list(STATUSES)},
                "note": {"type": "string"}}, ["job_id", "status"]), set_status),
        ]
