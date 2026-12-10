"""Applications worker: writes tailored CVs, cover letters and answers to
application questions from the owner's master CV, as drafts the owner sends.
Every document passes an honesty check against the master CV first."""

from __future__ import annotations

from ..applications.helper import DOC_KINDS, ApplicationHelper
from ..core.queue import Task
from .base import WorkerContext
from .tooling import ExtraTool, ToolWorker, tool_def


class ApplicationsWorker(ToolWorker):
    name = "applications"
    description = ("Job applications: tailored CVs, cover letters and answers to application questions, "
                   "written only from the owner's master CV. Drafts only.")
    max_turns = 10   # read CV, profile and job, then save (and possibly fix) several documents
    instructions = """Your job: write job application documents for {owner} to review and send personally. You never submit anything.
- If the tools say the helper is off, tell {owner} to send /plugin_approve applications read and stop.
- First call master_cv and career_profile. Call job_details when a job id is given. If there is no master CV, tell {owner} to save one with /cv and stop.
- Use ONLY facts from the master CV and profile. You may select, reorder and rephrase them to fit the job; never add skills, tools, degrees, employers, dates, numbers or achievements that are not there. If the job needs something {owner} lacks, do not hide it or invent it; mention it in your final note.
- Tailored CV: same facts, ordered and worded for this role, strongest matches first, about one page, plain text with clear headings.
- Cover letter: under 350 words, specific to the company and role, 3-4 short paragraphs, first person, no clichés.
- Answers: answer each question directly in first person, within any stated word limit.
- Write as {owner}. Never mention AI, assistants or automation.
- Save each document with save_application_doc. It checks honesty; if it refuses, fix exactly what it lists and save again.
- Finish with 2-3 lines: what you drafted, the strongest match, and any gap {owner} should address. Do not repeat the documents."""

    def __init__(self, helper: ApplicationHelper) -> None:
        self.helper = helper

    def extra_tools(self, ctx: WorkerContext) -> list[ExtraTool]:
        helper = self.helper

        def off():
            problem = helper.enabled_problem()
            return (problem, True) if problem else None

        async def master_cv(args: dict, task: Task, ctx: WorkerContext):
            return off() or ((helper.master_cv() or "No master CV saved. Tell the owner to save it with /cv."), False)

        async def profile(args: dict, task: Task, ctx: WorkerContext):
            return off() or ((helper.tracker.profile() or "No career profile saved."), False)

        async def job_details(args: dict, task: Task, ctx: WorkerContext):
            if off():
                return off()
            job = helper.tracker.store.get(int(args.get("job_id", 0)))
            if job is None:
                return "Job not found.", True
            return helper.tracker.detail(job.id), False

        async def save(args: dict, task: Task, ctx: WorkerContext):
            if off():
                return off()
            job_id = int(args.get("job_id") or 0) or None
            draft, message = await helper.save(str(args.get("kind", "")), str(args.get("title", "")),
                                               str(args.get("body", "")), job_id=job_id, task_id=task.id)
            return message, draft is None

        return [
            ExtraTool(tool_def("master_cv", "Get the owner's master CV (the only source of facts).", {}, []), master_cv),
            ExtraTool(tool_def("career_profile", "Get the owner's career profile.", {}, []), profile),
            ExtraTool(tool_def("job_details", "Get a tracked job's details.", {"job_id": {"type": "integer"}},
                               ["job_id"]), job_details),
            ExtraTool(tool_def("save_application_doc",
                               "Check one document for honesty against the master CV, then save and deliver it.", {
                                   "kind": {"type": "string", "enum": list(DOC_KINDS)},
                                   "job_id": {"type": "integer", "description": "Tracked job id, or 0"},
                                   "title": {"type": "string"}, "body": {"type": "string"}},
                               ["kind", "job_id", "title", "body"]), save),
        ]
