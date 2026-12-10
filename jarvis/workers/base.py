"""Worker interface and the shared context every worker receives."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from ..boss.notifier import Notifier
from ..boss.reports import approval_buttons, approval_text
from ..config import Settings
from ..core.approval import ApprovalGate, SubmitResult
from ..core.llm import LLMClient
from ..core.memory import Memory
from ..core.queue import Task, TaskQueue
from ..core.router import ModelRouter, estimate_tokens
from ..plugins.registry import PluginRegistry
from ..timeutil import utcnow


@dataclass
class WorkerOutcome:
    status: str  # "done" | "needs_input" | "failed"
    text: str


@dataclass
class WorkerContext:
    settings: Settings
    queue: TaskQueue
    router: ModelRouter
    llm: LLMClient
    memory: Memory
    approvals: ApprovalGate
    plugins: PluginRegistry
    notifier: Notifier
    now: Callable[[], datetime] = field(default=utcnow)

    async def request_approval(self, action: str, payload: dict[str, Any], *, summary: str,
                               requested_by: str, task_id: int | None = None) -> SubmitResult:
        """Submit an action to the approval gate and ask the owner if needed."""
        result = await self.approvals.submit(action, payload, summary=summary,
                                             requested_by=requested_by, task_id=task_id)
        if not result.executed and result.approval is not None:
            await self.notifier.send(approval_text(result.approval),
                                     buttons=approval_buttons(result.approval.id))
        return result


class Worker(ABC):
    name: str = "base"
    description: str = ""
    routable: bool = True   # False: the boss never routes free-text tasks to this worker
    prompt_overhead_tokens: int = 1500  # system prompt, tools and memory context

    def estimate_input_tokens(self, task: Task) -> int:
        return estimate_tokens(task.description) + self.prompt_overhead_tokens

    def extra_cost_estimate(self, task: Task, ctx: "WorkerContext") -> float:
        """Typical cost beyond the task's own model calls (sub-agents, paid tools)."""
        return 0.0

    @abstractmethod
    async def run(self, task: Task, ctx: WorkerContext) -> WorkerOutcome:
        ...
