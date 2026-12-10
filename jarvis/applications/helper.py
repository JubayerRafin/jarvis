"""Application helper (Phase 4 plug-in): tailored CVs, cover letters and
answers to application questions, as DRAFTS for the owner to send.

Honesty guard: before the owner sees a document, a cheap model compares it
with the master CV and career profile and lists any claim they do not
support. A draft with unsupported claims, or with any mention of AI, is
refused and rewritten. Nothing is ever submitted anywhere.
"""

from __future__ import annotations

import json
import logging

from ..attribution import scan_text
from ..boss.reports import usd
from ..core.budget import BudgetBlocked
from ..core.kv import KV
from ..core.router import estimate_tokens, short_model
from ..fiverr.drafts import Draft, DraftStore
from ..jobs.tracker import JobTracker
from ..plugins.registry import PluginManifest, PluginRegistry
from ..workers.base import WorkerContext

log = logging.getLogger(__name__)

CHANNEL = "applications"
DOC_KINDS = ("cv", "cover_letter", "answer")
CV_KEY = "apps.master_cv"

FACT_CHECK_PROMPT = """You check job application documents for honesty.

The ONLY true facts about the candidate are in this master CV and profile:
--- MASTER CV ---
{cv}
--- PROFILE ---
{profile}
--- END ---

Draft {kind}:
--- DRAFT ---
{draft}
--- END ---

List every claim in the draft about the candidate (skills, tools, degrees, schools, employers, job titles, dates, numbers, awards, achievements, languages) that the CV and profile do not support. Rephrasing and reordering true facts is fine. Ignore enthusiasm, motivation, and statements about the company or role. Return an empty list if everything is supported."""

CHECK_FORMAT = {"type": "json_schema", "schema": {
    "type": "object", "properties": {"unsupported": {"type": "array", "items": {"type": "string"}}},
    "required": ["unsupported"], "additionalProperties": False}}


def manifest() -> PluginManifest:
    return PluginManifest(name="applications",
                          description="Tailored CVs, cover letters and application answers (drafts only).")


class ApplicationHelper:
    def __init__(self, ctx: WorkerContext, drafts: DraftStore, tracker: JobTracker, kv: KV,
                 plugins: PluginRegistry) -> None:
        self.ctx = ctx
        self.drafts = drafts
        self.tracker = tracker
        self.kv = kv
        self.plugins = plugins

    def enabled_problem(self) -> str | None:
        if not self.plugins.is_approved("applications", "read"):
            return "The application helper is off. Turn it on with /plugin_approve applications read."
        return None

    def master_cv(self) -> str:
        return self.kv.get(CV_KEY, "")

    def set_master_cv(self, text: str) -> None:
        self.kv.set(CV_KEY, text.strip())

    async def fact_check(self, kind: str, body: str, task_id: int | None = None) -> list[str]:
        """Claims in the draft that the master CV and profile do not support."""
        prompt = FACT_CHECK_PROMPT.format(cv=self.master_cv()[:12000], profile=self.tracker.profile()[:4000],
                                          kind=kind.replace("_", " "), draft=body[:12000])
        tier = self.ctx.router.tier_for_role("applications", "fact_checker", default="cheap")
        res = await self.ctx.llm.call(tier=tier, messages=[{"role": "user", "content": prompt}],
                                      output_format=CHECK_FORMAT, agent="applications", purpose="fact_check",
                                      task_id=task_id)
        try:
            return [str(c) for c in json.loads(res.text).get("unsupported", []) if str(c).strip()]
        except (json.JSONDecodeError, TypeError):
            return ["the fact check could not be read; keep strictly to the master CV"]

    async def save(self, kind: str, title: str, body: str, *, job_id: int | None,
                   task_id: int | None) -> tuple[Draft | None, str]:
        """Check, store and deliver one document. Returns (draft or None, message for the writer)."""
        if kind not in DOC_KINDS:
            return None, f"kind must be one of {', '.join(DOC_KINDS)}"
        if not body.strip():
            return None, "The document is empty."
        credit = scan_text(f"{title}\n{body}", kind)
        if credit:
            return None, f"Remove the AI mention and save again ({credit[0].rule})."
        try:
            unsupported = await self.fact_check(kind, body, task_id)
        except BudgetBlocked as exc:
            return None, f"Not saved: {exc.decision.reason}"
        if unsupported:
            return None, ("Not saved. These claims are not supported by the master CV or profile; remove them "
                          "or reword them to what the CV says, then save again: " + "; ".join(unsupported[:10]))
        job = self.tracker.store.get(job_id) if job_id else None
        recipient = f"{job.company} · {job.role}" if job else ""
        draft = self.drafts.add(kind, title, body, recipient=recipient, task_id=task_id, channel=CHANNEL,
                                job_id=job.id if job else None, kinds=DOC_KINDS)
        label = {"cv": "Tailored CV", "cover_letter": "Cover letter", "answer": "Application answer"}[kind]
        header = f"📄 {label} draft #{draft.id}" + (f" for {recipient}" if recipient else "") + \
                 f": {draft.title}\nChecked against your master CV. Copy the next message, review it, and send it yourself."
        await self.ctx.notifier.send(header)
        await self.ctx.notifier.send(draft.body)
        if job:
            self.tracker.store.update(job.id, notes=(job.notes + f"\n{label} draft #{draft.id}").strip())
            if job.status in ("suggested", "interested"):
                self.tracker.set_status(job.id, "applying")
        return draft, f"Saved {label.lower()} draft #{draft.id}; the owner received it to copy."


class ApplicationCommands:
    def __init__(self, helper: ApplicationHelper) -> None:
        self.helper = helper

    def _check(self) -> None:
        problem = self.helper.enabled_problem()
        if problem:
            raise ValueError(problem)

    def cv(self, text: str = "") -> str:
        self._check()
        if text.strip():
            self.helper.set_master_cv(text)
            return "Saved your master CV. Tailored documents may only use facts from it and your career profile."
        return self.helper.master_cv() or ("No master CV yet. Send /cv followed by your full CV as text "
                                           "(education, experience, projects, skills, awards).")

    def apply(self, rest: str) -> str:
        """/apply <job id> [cv|cover|both|answer] [notes, or the questions to answer]"""
        self._check()
        job_part, _, remainder = rest.strip().partition(" ")
        if not job_part.isdigit():
            return "Usage: /apply <job id> [cv|cover|both|answer] [notes or the questions to answer]"
        job = self.helper.tracker.store.get(int(job_part))
        if job is None:
            return f"Job #{job_part} not found. See /jobs."
        if not self.helper.master_cv():
            return "Save your master CV first with /cv."
        first, _, after = remainder.strip().partition(" ")
        if first.lower() in ("cv", "cover", "both", "answer"):
            what, extra = first.lower(), after.strip()
        else:
            what, extra = "both", remainder.strip()
        wanted = {"cv": "a tailored CV", "cover": "a cover letter", "answer": "answers to the application questions below",
                  "both": "a tailored CV and a cover letter"}[what]
        description = (f"Write {wanted} for tracked job #{job.id}: {job.role} at {job.company}."
                       + (f"\nPosting: {job.url}" if job.url else "") + (f"\nNotes from the owner: {extra}" if extra else ""))
        ctx = self.helper.ctx
        tier = ctx.router.tier_for_kind("writing")
        estimate = ctx.router.estimate_task_cost(tier, estimate_tokens(self.helper.master_cv()) + 4000)
        task = ctx.queue.create(f"Application docs: {job.role} at {job.company}", description,
                                owner_agent="applications", kind="writing", tier=tier, estimated_cost_usd=estimate)
        return (f"📋 #{task.id} queued for applications: {wanted} for {job.company} · "
                f"{short_model(ctx.router.spec(tier).model)} · est {usd(estimate)}")

    def docs(self, job_id: str = "") -> str:
        self._check()
        drafts = self.helper.drafts.recent(15, channel=CHANNEL, job_id=int(job_id) if job_id.isdigit() else None)
        if not drafts:
            return "No application documents yet. Ask with /apply <job id>."
        return "\n".join(f"#{d.id} [{d.kind} · {d.status}] {d.title}" + (f" · {d.recipient}" if d.recipient else "")
                         for d in drafts) + "\nShow one with /draft <id>."
