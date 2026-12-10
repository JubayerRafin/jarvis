"""Worker pool: claims queued tasks, applies the budget gate, runs workers,
and reports each outcome to the owner with its cost."""

from __future__ import annotations

import asyncio
import logging

from ..boss.reports import budget_alert, task_report, usd
from ..core.budget import BudgetBlocked, BudgetGate
from ..core.queue import InvalidTransition, Task, TaskNotFound
from ..core.router import short_model
from .base import Worker, WorkerContext, WorkerOutcome

log = logging.getLogger(__name__)


class WorkerPool:
    def __init__(self, ctx: WorkerContext, budget: BudgetGate, workers: dict[str, Worker]) -> None:
        if "general" not in workers:
            raise ValueError("a 'general' worker is required as the default")
        self.ctx = ctx
        self.budget = budget
        self.workers = workers

    async def run_forever(self, stop: asyncio.Event) -> None:
        recovered = self.ctx.queue.recover_interrupted()
        if recovered:
            await self.ctx.notifier.send("🔄 Restarted. Re-queued tasks: " + ", ".join(f"#{i}" for i in recovered))
        cfg = self.ctx.settings.workers
        loops = [asyncio.create_task(self._loop(stop, cfg.poll_seconds)) for _ in range(cfg.concurrency)]
        await asyncio.gather(*loops)

    async def _loop(self, stop: asyncio.Event, poll: float) -> None:
        while not stop.is_set():
            try:
                ran = await self.run_once()
            except Exception:
                log.exception("worker loop error")
                ran = False
            if not ran:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=poll)
                except asyncio.TimeoutError:
                    pass

    async def run_once(self) -> bool:
        """Run the next queued task, if any. Returns True if a task was claimed."""
        task = self.ctx.queue.claim_next()
        if task is None:
            return False
        await self.process(task)
        return True

    async def process(self, task: Task) -> None:
        ctx, queue, router = self.ctx, self.ctx.queue, self.ctx.router
        worker = self.workers.get(task.owner_agent) or self.workers["general"]
        extra = {"task_id": task.id, "agent": worker.name}
        try:
            input_tokens = worker.estimate_input_tokens(task)
            typical = router.estimate_task_cost(task.tier, input_tokens) + worker.extra_cost_estimate(task, ctx)
            worst = router.worst_case_cost(task.tier, input_tokens)
            decision = self.budget.check(worst, typical, essential=task.essential, agent=worker.name)
            if not decision.allowed:
                queue.transition(task.id, "blocked_budget", detail=decision.reason)
                await ctx.notifier.send(f"⛔ #{task.id} blocked: {decision.reason}\nUse /retry {task.id} later.")
                return
            if decision.needs_approval and not task.cost_approved:
                queue.transition(task.id, "awaiting_approval", estimated_cost_usd=typical)
                model = short_model(router.spec(task.tier).model)
                await ctx.request_approval(
                    "task.run_expensive", {"task_id": task.id},
                    summary=(f"Run task #{task.id} \"{task.title}\" on {model}. "
                             f"Estimate {usd(typical)}, worst case per call {usd(worst)}."),
                    requested_by="budget", task_id=task.id)
                return

            log.info("task started", extra=extra)
            try:
                outcome = await worker.run(task, ctx)
            except BudgetBlocked as exc:
                queue.transition(task.id, "blocked_budget", detail=exc.decision.reason)
                await ctx.notifier.send(f"⛔ #{task.id} stopped: {exc.decision.reason}")
                return
            except Exception as exc:
                log.exception("task failed", extra=extra)
                outcome = WorkerOutcome("failed", f"{type(exc).__name__}: {str(exc)[:500]}")
            await self._finish(task, outcome)
        except (InvalidTransition, TaskNotFound) as exc:
            # The owner cancelled or deleted the task while it was running.
            log.info("task result discarded", extra={**extra, "reason": str(exc)})
        finally:
            await self._send_budget_alerts()

    async def _finish(self, task: Task, outcome: WorkerOutcome) -> None:
        ctx, queue = self.ctx, self.ctx.queue
        if outcome.status == "needs_input":
            queue.ask(task.id, outcome.text)
            msg_id = await ctx.notifier.send(f"❓ #{task.id} {outcome.text}\n(Reply to this message to answer.)")
            if msg_id is not None:
                queue.set_question_message(task.id, msg_id)
            return
        if outcome.status == "done":
            done = queue.complete(task.id, outcome.text)
            ctx.memory.add("task", done.title, outcome.text[:1500], tags=done.kind, source_task_id=done.id)
        else:
            done = queue.fail(task.id, outcome.text)
        log.info("task finished", extra={"task_id": task.id, "status": done.status, "cost_usd": done.cost_usd})
        await ctx.notifier.send(task_report(done, self.budget.spent(), self.budget.cap))

    async def _send_budget_alerts(self) -> None:
        for threshold in self.budget.pending_alerts():
            await self.ctx.notifier.send(
                budget_alert(threshold, self.budget.spent(), self.budget.cap, self.budget.forecast()))
