"""Tool-loop worker base: runs a task on the routed model with tools.

Every tool-loop worker gets memory search/save, ask_user and
request_approval, plus any approved plug-in tools. Subclasses add their own
tools with extra_tools() and their own instructions."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

from ..core.approval import REQUIRES_APPROVAL
from ..core.llm import echo_content
from ..core.memory import NOTE_KINDS
from ..core.queue import Task
from ..plugins.registry import PluginRegistry
from .base import Worker, WorkerContext, WorkerOutcome

log = logging.getLogger(__name__)

# Actions that have their own dedicated tools or flows, never offered generically.
PRIVATE_ACTION_PREFIXES = ("task.run_expensive", "plugin.", "calendar.", "devteam.")

BASE_PROMPT = """You are the {agent} worker in {owner}'s personal agent system. You receive one task, do it, and stop.

- Deliver the finished result directly. Be concrete and brief. Plain text for a Telegram message: short paragraphs or simple lists, no tables.
- Use memory_search when {owner}'s projects, decisions or preferences may matter. Use memory_save only for durable facts worth keeping (a decision, a preference, a project fact). The task result itself is saved automatically.
- If the task cannot be done well without information only {owner} has, call ask_user with one short question and stop.
- You cannot send messages, publish, post, delete, push code or spend money. If the task needs one of those, use a tool that asks for approval, or say in your result exactly what {owner} should do.
- Never say an action happened unless a tool result confirms it.
{instructions}
Now: {now} ({tz})."""

ToolHandler = Callable[[dict, Task, WorkerContext], Awaitable[tuple[str, bool]]]


@dataclass(frozen=True)
class ExtraTool:
    definition: dict
    handler: ToolHandler


def tool_def(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"name": name, "description": description, "input_schema": {
        "type": "object", "properties": properties, "required": required, "additionalProperties": False}}


class ToolWorker(Worker):
    instructions: str = ""
    max_turns: int | None = None   # tool rounds per task; None = [workers] max_tool_turns

    def extra_tools(self, ctx: WorkerContext) -> list[ExtraTool]:
        return []

    def _tools(self, ctx: WorkerContext):
        tools = [
            tool_def("memory_search", "Search the owner's saved notes on projects, decisions, preferences and past tasks.",
                     {"query": {"type": "string", "description": "Keywords to search for"}}, ["query"]),
            tool_def("memory_save", "Save a durable note for future tasks.", {
                "kind": {"type": "string", "enum": [k for k in NOTE_KINDS if k != "task"]},
                "title": {"type": "string"}, "body": {"type": "string"},
                "tags": {"type": "string", "description": "Comma-separated tags"}},
                ["kind", "title", "body"]),
            tool_def("ask_user", "Ask the owner one short clarifying question. The task pauses until they answer.",
                     {"question": {"type": "string"}}, ["question"]),
        ]
        risky = [a for a in ctx.approvals.actions()
                 if a.risk in REQUIRES_APPROVAL and not a.name.startswith(PRIVATE_ACTION_PREFIXES)]
        if risky:
            listing = "; ".join(f"{a.name}: {a.description}" for a in risky)
            tools.append(tool_def(
                "request_approval",
                f"Ask the owner to approve a risky action. It runs only if they approve. Actions: {listing}",
                {"action": {"type": "string", "enum": [a.name for a in risky]},
                 "payload": {"type": "object", "description": "Action arguments, e.g. {\"note_id\": 3}"},
                 "summary": {"type": "string", "description": "One line telling the owner what will happen"}},
                ["action", "payload", "summary"]))
        extras = {t.definition["name"]: t for t in self.extra_tools(ctx)}
        tools += [t.definition for t in extras.values()]
        plugin_tools = {}
        for plugin, spec in ctx.plugins.available_tools(self.name):
            if spec.name in extras:
                continue
            if spec.server_tool is not None:
                tools.append(dict(spec.server_tool))
                continue
            tools.append({"name": spec.name, "description": spec.description, "input_schema": spec.input_schema})
            plugin_tools[spec.name] = (plugin, spec)
        return tools, extras, plugin_tools

    async def _run_tool(self, name: str, args: dict, task: Task, ctx: WorkerContext,
                        extras: dict, plugin_tools: dict) -> tuple[str, bool]:
        if name in extras:
            return await extras[name].handler(args, task, ctx)
        if name == "memory_search":
            notes = ctx.memory.search(str(args.get("query", "")), limit=5)
            return ("\n".join(f"[{n.kind} #{n.id}] {n.title}: {n.body[:600]}" for n in notes)
                    or "No matching notes."), False
        if name == "memory_save":
            note = ctx.memory.add(str(args.get("kind", "fact")), str(args.get("title", "")),
                                  str(args.get("body", "")), str(args.get("tags", "")), source_task_id=task.id)
            return f"Saved note #{note.id}.", False
        if name == "request_approval":
            action = str(args.get("action", ""))
            if action.startswith(PRIVATE_ACTION_PREFIXES) or not ctx.approvals.requires_approval(action):
                return f"Action {action!r} cannot be requested here.", True
            res = await ctx.request_approval(action, dict(args.get("payload") or {}),
                                             summary=str(args.get("summary", action)),
                                             requested_by=self.name, task_id=task.id)
            return (f"Approval #{res.approval.id} requested. The action runs only if the owner approves; "
                    "do not assume it happened."), False
        if name in plugin_tools:
            plugin, spec = plugin_tools[name]
            if spec.write:
                if spec.validate is not None:
                    try:
                        spec.validate(args)
                    except Exception as exc:
                        return f"Not proposed: {exc}", True
                summary = (spec.summarize(args) if spec.summarize is not None
                           else f"{plugin}.{spec.name}: {json.dumps(args)[:300]}")
                action = PluginRegistry.action_name(plugin, spec.name)
                res = await ctx.request_approval(action, args, summary=summary,
                                                 requested_by=self.name, task_id=task.id)
                return (f"Approval #{res.approval.id} requested. Nothing has changed on GitHub or elsewhere "
                        "until the owner approves."), False
            out = spec.handler(args)
            if hasattr(out, "__await__"):
                out = await out
            return str(out), False
        return f"Unknown tool {name!r}.", True

    def system_prompt(self, ctx: WorkerContext) -> str:
        s = ctx.settings
        owner = s.app.owner_name
        instructions = self.instructions.format(owner=owner, tz=s.app.timezone)
        return BASE_PROMPT.format(
            agent=self.name, owner=owner, tz=s.app.timezone,
            instructions=("\n" + instructions + "\n") if instructions else "",
            now=ctx.now().astimezone(s.tz).strftime("%A %Y-%m-%d %H:%M"))

    async def run(self, task: Task, ctx: WorkerContext) -> WorkerOutcome:
        settings = ctx.settings
        system = self.system_prompt(ctx)
        notes = ctx.memory.context_for(f"{task.title} {task.description}",
                                       settings.memory.context_notes, settings.memory.context_max_chars)
        prompt = f"Task #{task.id}: {task.title}\n\n{task.description}"
        if task.deadline:
            prompt += f"\n\nDeadline: {task.deadline}"
        if notes:
            prompt += f"\n\nPossibly relevant notes:\n{notes}"
        tools, extras, plugin_tools = self._tools(ctx)
        messages: list[dict] = [{"role": "user", "content": prompt}]
        container = None

        turns = self.max_turns or settings.workers.max_tool_turns
        for _ in range(turns):
            res = await ctx.llm.call(tier=task.tier, system=system, messages=messages, tools=tools,
                                     agent=self.name, purpose="task", task_id=task.id,
                                     essential=task.essential, cache=True, container=container)
            container = res.container_id or container
            response = res.response
            if res.stop_reason == "refusal":
                return WorkerOutcome("failed", "The model declined this task. Try rephrasing it.")
            if res.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": echo_content(response)})
                continue
            tool_uses = [b for b in response.content if getattr(b, "type", None) == "tool_use"]
            if not tool_uses:
                text = res.text or "(The model returned no text.)"
                if res.stop_reason == "max_tokens":
                    text += "\n\n[Output was cut off at the length limit.]"
                return WorkerOutcome("done", text)

            messages.append({"role": "assistant", "content": echo_content(response)})
            results, question = [], None
            for use in tool_uses:
                args = use.input if isinstance(use.input, dict) else {}
                if use.name == "ask_user":
                    question = str(args.get("question", "")).strip() or "Can you clarify this task?"
                    out, is_error = "Question sent to the owner.", False
                else:
                    try:
                        out, is_error = await self._run_tool(use.name, args, task, ctx, extras, plugin_tools)
                    except Exception as exc:
                        log.exception("tool failed", extra={"task_id": task.id, "tool": use.name})
                        out, is_error = f"Tool error: {exc}", True
                results.append({"type": "tool_result", "tool_use_id": use.id,
                                "content": out[:8000], "is_error": is_error})
            if question:
                return WorkerOutcome("needs_input", question)
            messages.append({"role": "user", "content": results})

        return WorkerOutcome("failed", f"Stopped after {turns} tool rounds without a final answer.")
