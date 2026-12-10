"""Research reader: a small agent that answers ONE sub-question with the
approved search tools and returns cited findings. The research lead runs
several readers in parallel. Readers use the cheap tier by default
([agents.research] roles.reader) and are capped at a few tool rounds."""

from __future__ import annotations

import logging

from ..core.budget import BudgetBlocked
from ..core.llm import echo_content
from ..core.queue import Task
from ..workers.base import WorkerContext

log = logging.getLogger(__name__)

READER_PROMPT = """You are a research reader in {owner}'s personal agent system. Answer ONE sub-question with the search tools, then stop.
- Search, read the most relevant sources, and report findings as short bullet points.
- Cite every finding with its link, and give dates. Prefer recent and primary sources.
- Say when sources disagree, and say plainly if you found nothing reliable.
- At most about 200 words. No introduction.
Now: {now} ({tz})."""


def search_tools(ctx: WorkerContext, agent: str = "research") -> tuple[list[dict], dict]:
    """Approved search tools for research agents: (definitions, client handlers)."""
    defs, handlers = [], {}
    for _, spec in ctx.plugins.available_tools(agent):
        if spec.write:
            continue
        if spec.server_tool is not None:
            defs.append(dict(spec.server_tool))
        elif spec.handler is not None:
            defs.append({"name": spec.name, "description": spec.description, "input_schema": spec.input_schema})
            handlers[spec.name] = spec.handler
    return defs, handlers


class ResearchReader:
    def __init__(self, ctx: WorkerContext, task: Task, tier: str, turns: int) -> None:
        self.ctx = ctx
        self.task = task
        self.tier = tier
        self.turns = turns

    async def run(self, question: str) -> str:
        ctx, s = self.ctx, self.ctx.settings
        tools, handlers = search_tools(ctx)
        system = READER_PROMPT.format(owner=s.app.owner_name, tz=s.app.timezone,
                                      now=ctx.now().astimezone(s.tz).strftime("%A %Y-%m-%d %H:%M"))
        messages: list[dict] = [{"role": "user", "content": f"Sub-question: {question}"}]
        container = None
        last_text = ""
        for _ in range(self.turns):
            try:
                res = await ctx.llm.call(tier=self.tier, system=system, messages=messages, tools=tools,
                                         agent="research", purpose="reader", task_id=self.task.id,
                                         essential=self.task.essential, cache=True, container=container)
            except BudgetBlocked as exc:
                return f"(stopped: {exc.decision.reason})"
            container = res.container_id or container
            last_text = res.text or last_text
            if res.stop_reason == "refusal":
                return "(the model declined this sub-question)"
            if res.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": echo_content(res.response)})
                continue
            uses = [b for b in res.response.content if getattr(b, "type", None) == "tool_use"]
            if not uses:
                return res.text or "(no findings)"
            messages.append({"role": "assistant", "content": echo_content(res.response)})
            results = []
            for use in uses:
                handler = handlers.get(use.name)
                try:
                    out = await handler(use.input) if handler else f"Unknown tool {use.name!r}."
                    is_error = handler is None
                except Exception as exc:
                    log.warning("reader tool failed", extra={"task_id": self.task.id, "tool": use.name})
                    out, is_error = f"Tool error: {exc}", True
                results.append({"type": "tool_result", "tool_use_id": use.id,
                                "content": str(out)[:8000], "is_error": is_error})
            messages.append({"role": "user", "content": results})
        return last_text or "(ran out of rounds before finishing)"
