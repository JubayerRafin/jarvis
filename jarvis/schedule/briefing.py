"""Morning briefing: today's events, overlaps, upcoming deadlines, what is
waiting on you, and spend. Built without a model (free); optionally adds a
short suggested plan from the cheap model."""

from __future__ import annotations

import logging
from datetime import date

from ..boss.reports import usd
from ..core.budget import BudgetBlocked, BudgetGate
from ..core.queue import OPEN_STATUSES
from ..workers.base import WorkerContext
from .service import ScheduleService

log = logging.getLogger(__name__)

PLAN_PROMPT = """Below is {owner}'s day and open work. Write a suggested plan for today in at most 4 short lines: what to do first and when, and anything at risk. Plain text, no greeting, no tables.

{facts}"""


def days_label(target: date, today: date) -> str:
    delta = (target - today).days
    if delta < 0:
        return f"{-delta} days overdue"
    return {0: "today", 1: "tomorrow"}.get(delta, f"in {delta} days")


class Briefing:
    def __init__(self, ctx: WorkerContext, budget: BudgetGate, schedule: ScheduleService) -> None:
        self.ctx = ctx
        self.budget = budget
        self.schedule = schedule

    def text(self) -> str:
        svc, tz = self.schedule, self.schedule.tz
        today = svc.local_now().date()
        lines = [f"☀️ {today:%a} {today.day} {today:%b}"]

        events = [e for e in svc.calendar.day(today) if e.kind == "event"]
        lines.append("Today:")
        lines += [f"• {svc.fmt_event(e).split(' ', 1)[1]}" for e in events] or ["• Nothing scheduled."]
        for a, b in svc.conflicts_in(1):
            lines.append(f"⚠️ Overlap: #{a.id} {a.title} and #{b.id} {b.title}")

        days = svc.cfg.deadline_days_ahead
        deadline_lines = []
        for e in svc.agenda(days + 1):
            if e.kind == "deadline":
                deadline_lines.append(
                    f"• {svc.fmt_event(e).split(' ', 1)[1]} · {days_label(e.start.astimezone(tz).date(), today)}")
        for t in svc.task_deadlines(days):
            due = date.fromisoformat(t.deadline)
            deadline_lines.append(f"• task #{t.id} {t.title} · due {due:%a} {due.day} {due:%b} · "
                                  f"{days_label(due, today)}")
        if deadline_lines:
            lines.append(f"Deadlines (next {days} days):")
            lines += deadline_lines

        queue = self.ctx.queue
        waiting = queue.list(["needs_input"], limit=5)
        approvals = self.ctx.approvals.pending()
        if waiting or approvals:
            parts = [f"❓ #{t.id}" for t in waiting]
            if approvals:
                parts.append(f"🔐 {len(approvals)} approval{'s' if len(approvals) > 1 else ''}")
            lines.append("Waiting on you: " + ", ".join(parts))
        open_count = len(queue.list(OPEN_STATUSES, limit=100))
        lines.append(f"Open tasks: {open_count} · Spend: {usd(self.budget.spent())} of "
                     f"{usd(self.budget.cap)} this month")
        return "\n".join(lines)

    async def compose(self, use_model: bool) -> str:
        facts = self.text()
        if not use_model:
            return facts
        open_tasks = self.ctx.queue.list(OPEN_STATUSES, limit=10)
        task_lines = "\n".join(
            f"- #{t.id} {t.title} (priority {t.priority}{', due ' + t.deadline if t.deadline else ''})"
            for t in open_tasks) or "- none"
        prompt = PLAN_PROMPT.format(owner=self.ctx.settings.app.owner_name,
                                    facts=f"{facts}\n\nOpen tasks:\n{task_lines}")
        tier = self.ctx.router.tier_for_role("schedule", "briefing", default="cheap")
        try:
            res = await self.ctx.llm.call(tier=tier, messages=[{"role": "user", "content": prompt}],
                                          agent="schedule", purpose="briefing")
        except BudgetBlocked:
            return facts
        except Exception:
            log.exception("briefing plan failed")
            return facts
        if res.stop_reason == "refusal" or not res.text:
            return facts
        return f"{facts}\n\nSuggested plan:\n{res.text}"
