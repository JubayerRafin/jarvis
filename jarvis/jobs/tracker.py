"""Job tracker logic, the job watch and Telegram commands.

- save(): store a posting (de-duplicated by link, or by company + role).
- Deadlines of jobs you are interested in or applying to go into the
  calendar (so the morning briefing shows them) with reminders N days before.
  Reminders stop when you move a job to applied or later.
- The job watch runs saved searches with paid web search on the configured
  days and saves good fits as "suggested" for you to review.
Nothing here applies, sends or submits anything.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta

from ..boss.reports import usd
from ..core.budget import BudgetBlocked
from ..core.kv import KV
from ..core.llm import echo_content
from ..core.router import estimate_tokens, short_model
from ..plugins.registry import PluginManifest, PluginRegistry
from ..research.reader import search_tools
from ..schedule.service import ScheduleService
from ..timeutil import parse_iso
from ..workers.base import WorkerContext
from .store import CLOSED, KINDS, REMIND_STATUSES, STATUSES, Job, JobStore, posting_key

log = logging.getLogger(__name__)

PROFILE_KEY = "jobs.career_profile"
STATUS_ICON = {"suggested": "💡", "interested": "⭐", "applying": "✍️", "applied": "📨", "interview": "🗣",
               "offer": "🎉", "rejected": "✖️", "withdrawn": "↩️", "archived": "🗄"}

WATCH_PROMPT = """You look for open job and internship postings for {owner}.
Career profile:
{profile}

Search the web for current postings matching: "{query}". Then call report_postings once with the real postings you found: only postings whose page you saw in the results, with that page's URL. Never invent a posting, company, URL or deadline. For each, rate the fit with the profile from 1 (poor) to 5 (excellent) and give one short reason. Today is {today}; skip postings that are clearly closed."""


def manifest() -> PluginManifest:
    return PluginManifest(name="jobs", description="Job and internship tracker: pipeline, deadlines, job watch.")


class JobTracker:
    def __init__(self, ctx: WorkerContext, store: JobStore, schedule: ScheduleService, kv: KV,
                 plugins: PluginRegistry) -> None:
        self.ctx = ctx
        self.store = store
        self.schedule = schedule
        self.kv = kv
        self.plugins = plugins

    @property
    def cfg(self):
        return self.ctx.settings.jobs

    def enabled_problem(self) -> str | None:
        if not self.plugins.is_approved("jobs", "read"):
            return "The job tracker is off. Turn it on with /plugin_approve jobs read."
        return None

    def profile(self) -> str:
        return self.kv.get(PROFILE_KEY, "")

    def set_profile(self, text: str) -> None:
        self.kv.set(PROFILE_KEY, text.strip())

    # ---- saving and status ------------------------------------------------------
    def save(self, company: str, role: str, *, url: str = "", location: str = "", kind: str = "internship",
             deadline: str | None = None, fit_score: int | None = None, fit_reason: str = "", notes: str = "",
             status: str = "interested", source: str = "manual") -> tuple[Job, bool]:
        """Returns (job, is_new). An existing posting is updated, not duplicated."""
        deadline = self._clean_date(deadline)
        existing = self.store.find(url, company, role)
        if existing:
            values = {k: v for k, v in {"deadline": deadline, "location": location, "fit_reason": fit_reason,
                                         "notes": notes}.items() if v}
            if fit_score:
                values["fit_score"] = max(1, min(5, int(fit_score)))
            job = self.store.update(existing.id, **values) if values else existing
            self._sync_deadline(job)
            return job, False
        job = self.store.add(company, role, url=url, location=location, kind=kind, status=status,
                             deadline=deadline, notes=notes, fit_score=fit_score, fit_reason=fit_reason, source=source)
        self._sync_deadline(job)
        return self.store.get(job.id), True

    def set_status(self, job_id: int, status: str, note: str = "") -> Job:
        job = self.store.get(job_id)
        if job is None:
            raise ValueError(f"Job #{job_id} not found.")
        values: dict = {"status": status}
        if note.strip():
            stamp = self.schedule.local_now().strftime("%Y-%m-%d")
            values["notes"] = (job.notes + f"\n{stamp} {status}: {note.strip()}").strip()
        job = self.store.update(job_id, **values)
        self._sync_deadline(job)
        return job

    @staticmethod
    def _clean_date(value: str | None) -> str | None:
        if not value or not str(value).strip():
            return None
        try:
            return date.fromisoformat(str(value).strip()[:10]).isoformat()
        except ValueError:
            return None

    def _sync_deadline(self, job: Job) -> None:
        """Calendar deadline and reminders while you still need to apply; none after."""
        scheduler = self.schedule.scheduler
        if job.event_id:
            scheduler.cancel_for_event(job.event_id)
        if job.status not in REMIND_STATUSES or not job.deadline:
            return
        due = date.fromisoformat(job.deadline)
        if due < self.schedule.local_now().date():
            return
        if not job.event_id:
            event, _ = self.schedule.add_event(f"Apply: {job.role} at {job.company}", job.deadline, kind="deadline",
                                               category="internship" if job.kind == "internship" else "other",
                                               reminder_minutes=0)
            job = self.store.update(job.id, event_id=event.id)
        tz = self.schedule.tz
        for days in sorted(set(self.cfg.remind_days), reverse=True):
            at = datetime.combine(due - timedelta(days=days), time(9, 0), tzinfo=tz)
            if at > self.ctx.now():
                when = "tomorrow" if days == 1 else f"in {days} days"
                scheduler.add("reminder", at, {"text": f"Application deadline {when}: {job.role} at "
                                                       f"{job.company} (#{job.id}). /job {job.id}"},
                              event_id=job.event_id)

    # ---- views ----------------------------------------------------------------------
    def line(self, job: Job) -> str:
        parts = [f"{STATUS_ICON.get(job.status, '·')} #{job.id} {job.role} — {job.company}"]
        if job.location:
            parts.append(job.location)
        if job.deadline:
            days = (date.fromisoformat(job.deadline) - self.schedule.local_now().date()).days
            parts.append(f"due {job.deadline}" + (f" ({days}d)" if 0 <= days <= 14 else " (passed)" if days < 0 else ""))
        if job.fit_score:
            parts.append(f"fit {job.fit_score}/5")
        return " · ".join(parts)

    def follow_ups(self) -> list[Job]:
        cutoff = self.ctx.now() - timedelta(days=self.cfg.follow_up_days)
        return [j for j in self.store.list(["applied"]) if parse_iso(j.status_changed_at) <= cutoff]

    def pipeline(self) -> str:
        active = [s for s in STATUSES if s not in CLOSED]
        jobs = self.store.list(active)
        if not jobs:
            return "No jobs tracked. Paste a posting with /job_add, or set a search with /job_watch_add."
        lines = ["💼 Job pipeline"]
        for status in active:
            group = [j for j in jobs if j.status == status]
            if group:
                lines.append(f"{status.title()}:")
                lines += [f"  {self.line(j)}" for j in group]
        due = self.follow_ups()
        if due:
            lines.append("Follow up (applied, no update for "
                         f"{self.cfg.follow_up_days}+ days): " + ", ".join(f"#{j.id} {j.company}" for j in due))
        closed = len(self.store.list(list(CLOSED), limit=500))
        if closed:
            lines.append(f"Closed: {closed}")
        return "\n".join(lines)

    def detail(self, job_id: int) -> str:
        job = self.store.get(job_id)
        if job is None:
            return f"Job #{job_id} not found."
        lines = [self.line(job), f"Status: {job.status} · {job.kind} · from {job.source}"]
        if job.url:
            lines.append(job.url)
        if job.fit_reason:
            lines.append(f"Fit: {job.fit_reason}")
        if job.notes:
            lines.append(f"Notes:\n{job.notes[-1500:]}")
        return "\n".join(lines)


class JobWatch:
    """Runs saved searches with web search and saves good fits as suggestions."""

    def __init__(self, tracker: JobTracker) -> None:
        self.tracker = tracker

    @property
    def ctx(self) -> WorkerContext:
        return self.tracker.ctx

    def problem(self) -> str | None:
        p = self.tracker.enabled_problem()
        if p:
            return p
        if not self.tracker.plugins.is_approved("web", "read"):
            return "The job watch needs web search: /plugin_approve web read ($0.01 per search)."
        if not self.tracker.profile():
            return "Save your career profile first with /career_profile <skills, study, goals, location>."
        return None

    async def _search(self, query: str) -> list[dict]:
        ctx, s = self.ctx, self.ctx.settings
        tools = [dict(t, max_uses=self.tracker.cfg.watch_searches_per_query)
                 for t in search_tools(ctx, "jobs")[0] if t.get("name") == "web_search"]
        found: list[dict] = []
        tools.append({"name": "report_postings", "description": "Report the postings found.",
                      "input_schema": {"type": "object", "properties": {"postings": {"type": "array", "items": {
                          "type": "object", "properties": {
                              "company": {"type": "string"}, "role": {"type": "string"}, "url": {"type": "string"},
                              "location": {"type": "string"}, "kind": {"type": "string", "enum": list(KINDS)},
                              "deadline": {"type": "string", "description": "YYYY-MM-DD or empty"},
                              "fit": {"type": "integer"}, "reason": {"type": "string"}},
                          "required": ["company", "role", "url", "location", "kind", "deadline", "fit", "reason"],
                          "additionalProperties": False}}},
                          "required": ["postings"], "additionalProperties": False}})
        system = WATCH_PROMPT.format(owner=s.app.owner_name, profile=self.tracker.profile(), query=query,
                                     today=self.tracker.schedule.local_now().strftime("%Y-%m-%d"))
        messages: list[dict] = [{"role": "user", "content": f"Find postings for: {query}"}]
        container = None
        tier = ctx.router.tier_for_role("jobs", "watcher", default="cheap")
        for _ in range(4):
            res = await ctx.llm.call(tier=tier, system=system, messages=messages, tools=tools, agent="jobs",
                                     purpose="watch", cache=True, container=container)
            container = res.container_id or container
            if res.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": echo_content(res.response)})
                continue
            uses = [b for b in res.response.content if getattr(b, "type", None) == "tool_use"]
            report = next((u for u in uses if u.name == "report_postings"), None)
            if report is not None:
                found = list(report.input.get("postings") or [])
                break
            if not uses:
                break
            messages.append({"role": "assistant", "content": echo_content(res.response)})
            messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": u.id,
                                                          "content": "Unknown tool.", "is_error": True} for u in uses]})
        return found

    async def run(self) -> str | None:
        if self.problem():
            return None
        tracker, store = self.tracker, self.tracker.store
        suggested: list[Job] = []
        for search in store.searches()[: tracker.cfg.max_queries]:
            try:
                postings = await self._search(search.query)
            except BudgetBlocked:
                break
            except Exception:
                log.warning("job watch search failed", extra={"query": search.query}, exc_info=True)
                continue
            for p in postings:
                key = posting_key(str(p.get("url", "")), str(p.get("company", "")), str(p.get("role", "")))
                if not p.get("url") or store.seen(search.id, key):
                    continue
                store.mark_seen(search.id, key)
                if int(p.get("fit") or 0) < tracker.cfg.min_fit or store.find(p["url"], p["company"], p["role"]):
                    continue
                job, _ = tracker.save(p["company"], p["role"], url=p["url"], location=p.get("location", ""),
                                      kind=p.get("kind", "internship"), deadline=p.get("deadline"),
                                      fit_score=p.get("fit"), fit_reason=p.get("reason", ""),
                                      status="suggested", source=f"watch: {search.query}")
                suggested.append(job)
        if not suggested:
            return None
        lines = [f"💼 Job watch · {len(suggested)} new suggestion{'s' if len(suggested) != 1 else ''}"]
        for job in suggested:
            lines.append(f"{tracker.line(job)}\n  {job.url}\n  → {job.fit_reason}")
        lines.append("Track one with /job_status <id> interested, or /job_status <id> archived to drop it.")
        return "\n".join(lines)


class JobCommands:
    def __init__(self, tracker: JobTracker, watch: JobWatch) -> None:
        self.tracker = tracker
        self.watch = watch

    def _check(self) -> None:
        problem = self.tracker.enabled_problem()
        if problem:
            raise ValueError(problem)

    def profile(self, text: str = "") -> str:
        self._check()
        if text.strip():
            self.tracker.set_profile(text)
            return "Saved your career profile. Fit checks use only what it says."
        return self.tracker.profile() or ("No career profile yet. Save one with /career_profile followed by your "
                                          "skills, study, experience, goals, location and visa constraints.")

    def add(self, text: str) -> str:
        """Queue a task for the jobs worker to read the posting and track it."""
        self._check()
        if not text.strip():
            return "Usage: /job_add <posting text or link>"
        ctx = self.tracker.ctx
        tier = ctx.router.tier_for_kind("routine")
        estimate = ctx.router.estimate_task_cost(tier, estimate_tokens(text) + 3000)
        task = ctx.queue.create("Track a job posting", f"Track this job or internship posting:\n\n{text.strip()}",
                                owner_agent="jobs", kind="routine", tier=tier, estimated_cost_usd=estimate)
        return f"📋 #{task.id} queued for jobs · {short_model(ctx.router.spec(tier).model)} · est {usd(estimate)}"

    def list(self) -> str:
        self._check()
        return self.tracker.pipeline()

    def show(self, job_id: int) -> str:
        self._check()
        return self.tracker.detail(job_id)

    def status(self, job_id: int, status: str, note: str = "") -> str:
        self._check()
        if status not in STATUSES:
            return f"Usage: /job_status <id> <{'|'.join(STATUSES)}> [note]"
        job = self.tracker.set_status(job_id, status, note)
        extra = " Deadline reminders are on." if job.status in REMIND_STATUSES and job.deadline else ""
        return f"{self.tracker.line(job)}{extra}"

    def watch_add(self, query: str) -> str:
        self._check()
        if len(query.strip()) < 3:
            return "Usage: /job_watch_add <search>, e.g. /job_watch_add summer 2027 ML internship Seoul"
        if len(self.tracker.store.searches()) >= self.tracker.cfg.max_queries:
            return f"You already have {self.tracker.cfg.max_queries} searches. Remove one with /job_watch_remove <id>."
        search = self.tracker.store.add_search(query)
        problem = self.watch.problem()
        days = ", ".join(self.tracker.cfg.watch_days)
        return f"🔎 Watching #{search.id}: {search.query} ({days})" + (f"\n{problem}" if problem else "")

    def watch_list(self) -> str:
        self._check()
        searches = self.tracker.store.searches()
        if not searches:
            return "No job searches. Add one with /job_watch_add <search>."
        problem = self.watch.problem()
        return "\n".join([f"#{s.id} {s.query}" for s in searches] +
                         [f"Runs {', '.join(self.tracker.cfg.watch_days)} at {self.tracker.cfg.watch_time}."
                          + (f" {problem}" if problem else "")])

    def watch_remove(self, search_id: int) -> str:
        self._check()
        return (f"Stopped search #{search_id}." if self.tracker.store.stop_search(search_id)
                else f"Search #{search_id} is not active.")

    async def watch_now(self) -> str:
        problem = self.watch.problem()
        if problem:
            return problem
        if not self.tracker.store.searches():
            return "No job searches. Add one with /job_watch_add <search>."
        return await self.watch.run() or "No new postings that fit."
