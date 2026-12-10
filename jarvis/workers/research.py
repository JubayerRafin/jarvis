"""Research lead: researches any topic. For broad questions it splits the
work into sub-questions, runs reader agents in parallel, and writes one
cited report. It also does novelty checks for ideas, newest papers first."""

from __future__ import annotations

import asyncio

from ..core.queue import Task
from ..research.reader import ResearchReader, search_tools
from .base import WorkerContext
from .tooling import ExtraTool, ToolWorker, tool_def


class ResearchWorker(ToolWorker):
    name = "research"
    description = ("Research on any topic: web and paper search, parallel reader agents, cited reports, "
                   "and novelty checks for ideas.")
    instructions = """Your job: research what {owner} asks, on any topic, and write a short cited report.
- Small, focused question: search yourself. Broad question: call delegate_research once with 2-3 distinct sub-questions; reader agents answer them in parallel. Then fill gaps yourself if needed.
- Report: the answer first in 2-3 sentences, then key findings as bullets with [n] citations, then "Sources:" as a numbered list of links with dates. Under about 400 words unless {owner} asks for more. Say what is uncertain or contested.
- Novelty checks (when {owner} asks whether an idea is new): search papers newest first with papers_search, and the web if available. List the closest prior work with dates and links. Give the verdict only as "Prior work exists: ..." or "No close prior work found in the N papers checked (this is not proof of novelty)". Never call an idea new without this check. Then suggest 2-3 concrete, buildable contributions (features, experiments, datasets), not new wording for existing features.
- If you have no search tools (web_search, web_fetch or papers_search), {owner} has not approved them yet: say they can send /plugin_approve web read and /plugin_approve papers read. For a novelty check, stop there. For other questions you may answer from your own knowledge, marked clearly as not checked against sources."""

    def extra_tools(self, ctx: WorkerContext) -> list[ExtraTool]:
        cfg = ctx.settings.research

        async def delegate(args: dict, task: Task, ctx: WorkerContext):
            questions = [str(q).strip() for q in (args.get("questions") or []) if str(q).strip()]
            if not questions:
                return "Give at least one sub-question.", True
            if not search_tools(ctx)[0]:
                return ("No search plug-in is approved, so readers cannot search. The owner can send "
                        "/plugin_approve web read or /plugin_approve papers read."), True
            questions = questions[:cfg.max_readers]
            tier = ctx.router.tier_for_role(self.name, "reader", default="cheap")
            readers = [ResearchReader(ctx, task, tier, cfg.reader_turns) for _ in questions]
            answers = await asyncio.gather(*(r.run(q) for r, q in zip(readers, questions)),
                                           return_exceptions=True)
            parts = []
            for i, (q, a) in enumerate(zip(questions, answers), 1):
                text = f"(reader failed: {a})" if isinstance(a, Exception) else a
                parts.append(f"Sub-question {i}: {q}\n{text}")
            return "\n\n".join(parts), False

        return [ExtraTool(tool_def(
            "delegate_research",
            f"Run up to {cfg.max_readers} reader agents in parallel, one per sub-question. Each searches "
            "and returns cited findings. Use once per task for broad questions.",
            {"questions": {"type": "array", "items": {"type": "string"},
                           "description": "Distinct, specific sub-questions"}},
            ["questions"]), delegate)]

    def extra_cost_estimate(self, task: Task, ctx: WorkerContext) -> float:
        """Typical cost of the parallel readers and their searches."""
        cfg, router = ctx.settings.research, ctx.router
        tier = router.tier_for_role(self.name, "reader", default="cheap")
        readers = cfg.max_readers
        return round(readers * router.estimate_task_cost(tier, 3000) + router.search_cost(readers * 3), 6)
