"""Study and internship prep commands. Each creates a task for the coach worker."""

from __future__ import annotations

from .boss.reports import usd
from .core.router import estimate_tokens, short_model
from .plugins.registry import PluginRegistry
from .workers.base import WorkerContext


class PrepCommands:
    def __init__(self, ctx: WorkerContext, plugins: PluginRegistry, jobs) -> None:
        self.ctx = ctx
        self.plugins = plugins
        self.jobs = jobs   # JobStore

    def _check(self) -> None:
        if not self.plugins.is_approved("prep", "read"):
            raise ValueError("Prep is off. Turn it on with /plugin_approve prep read.")

    def _queue(self, title: str, description: str, kind: str = "writing") -> str:
        router = self.ctx.router
        tier = router.tier_for_kind(kind)
        estimate = router.estimate_task_cost(tier, estimate_tokens(description) + 6000)
        task = self.ctx.queue.create(title, description, owner_agent="coach", kind=kind, tier=tier,
                                     estimated_cost_usd=estimate)
        return f"📋 #{task.id} queued for coach: {title} · {short_model(router.spec(tier).model)} · est {usd(estimate)}"

    def _job(self, token: str):
        if token.isdigit():
            job = self.jobs.get(int(token))
            if job is None:
                raise ValueError(f"Job #{token} not found. See /jobs.")
            return job
        return None

    def prep(self, rest: str) -> str:
        self._check()
        token, _, notes = rest.strip().partition(" ")
        job = self._job(token)
        if job is None:
            return "Usage: /prep <job id> [notes]"
        return self._queue(f"Interview prep: {job.role} at {job.company}",
                           f"Make an interview prep pack for tracked job #{job.id}: {job.role} at {job.company}."
                           + (f"\nNotes: {notes.strip()}" if notes.strip() else ""))

    def practice(self, rest: str) -> str:
        self._check()
        if not rest.strip():
            return "Usage: /practice <job id or topic> [number of questions]"
        words = rest.strip().split()
        count = int(words[-1]) if len(words) > 1 and words[-1].isdigit() else 5
        target = " ".join(words[:-1]) if len(words) > 1 and words[-1].isdigit() else rest.strip()
        job = self._job(target)
        about = f"tracked job #{job.id}: {job.role} at {job.company}" if job else f"the topic: {target}"
        out = self._queue(f"Practice interview: {job.company if job else target}",
                          f"Run a practice interview for {about}. Ask {min(count, 10)} questions, one at a time.")
        return out + "\nAnswer each question by replying to it."

    def study_plan(self, rest: str) -> str:
        self._check()
        if len(rest.strip()) < 5:
            return "Usage: /study_plan <goal, deadline and hours per week>"
        return self._queue("Study plan", f"Make a study plan and put the sessions in the calendar. Goal: {rest.strip()}")
