"""General worker: runs a task on the routed model with a small tool loop.

Tools: memory search/save, ask the owner a question, request approval for a
risky action, and any plug-in tools the owner has approved.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from ..core.memory import NOTE_KINDS
from ..core.approval import REQUIRES_APPROVAL
from ..core.llm import echo_content
from ..core.queue import Task
from ..plugins.registry import PluginRegistry
from ..timeutil import utcnow
from .base import Worker, WorkerContext, WorkerOutcome

log = logging.getLogger(__name__)

INTERNAL_ACTIONS = {"task.run_expensive"}

SYSTEM_PROMPT = """You are a worker agent in {owner}'s personal agent system. You receive one task, do it, and stop.

- Deliver the finished result directly. Be concrete and brief. Plain text for a Telegram message: short paragraphs or simple lists, no tables.
- Use memory_search when {owner}'s projects, decisions or preferences may matter. Use memory_save only for durable facts worth keeping (a decision, a preference, a project fact). The task result itself is saved automatically.
- If the task cannot be done well without information only {owner} has, call ask_user with one short question and stop.
- You cannot send messages, publish, post, delete, push code or spend money. If the task needs one of those, call request_approval with a listed action, or say in your result exactly what {owner} should do.
- Never say an action happened unless a tool result confirms it.

Today is {today}."""


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"name": name, "description": description, "input_schema": {
        "type": "object", "properties": properties, "required": required, "additionalProperties": False}}


class GeneralWorker(Worker):
    name = "general"
    description = "Handles any task that no specialised worker owns."

    def _tools(self, ctx: WorkerContext) -> tuple[list[dict], dict[str, tuple[str, Any]]]:
        tools = [
            _tool("memory_search", "Search the owner's saved notes on projects, decisions, preferences and past tasks.",
                  {"query": {"type": "string", "description": "Keywords to search for"}}, ["query"]),
            _tool("memory_save", "Save a durable note for future tasks.", {
                "kind": {"type": "string", "enum": [k for k in NOTE_KINDS if k != "task"]},
                "title": {"type": "string"}, "body": {"type": "string"},
                "tags": {"type": "string", "description": "Comma-separated tags"}},
                ["kind", "title", "body"]),
            _tool("ask_user", "Ask the owner one short clarifying question. The task pauses until they answer.",
                  {"question": {"type": "string"}}, ["question"]),
        ]
        risky = [a for a in ctx.approvals.actions()
                 if a.risk in REQUIRES_APPROVAL and a.name not in INTERNAL_ACTIONS
                 and not a.name.startswith("plugin.")]
        if risky:
            listing = "; ".join(f"{a.name}: {a.description}" for a in risky)
            tools.append(_tool(
                "request_approval",
                f"Ask the owner to approve a risky action. It runs only if they approve. Actions: {listing}",
                {"action": {"type": "string", "enum": [a.name for a in risky]},
                 "payload": {"type": "object", "description": "Action arguments, e.g. {\"note_id\": 3}"},
                 "summary": {"type": "string", "description": "One line telling the owner what will happen"}},
                ["action", "payload", "summary"]))
        plugin_tools: dict[str, tuple[str, Any]] = {}
        for plugin, spec in ctx.plugins.available_tools():
            tools.append({"name": spec.name, "description": spec.description, "input_schema": spec.input_schema})
            plugin_tools[spec.name] = (plugin, spec)
        return tools, plugin_tools

    async def _run_tool(self, name: str, args: dict, task: Task, ctx: WorkerContext,
                        plugin_tools: dict[str, tuple[str, Any]]) -> tuple[str, bool]:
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
            if action in INTERNAL_ACTIONS or action.startswith("plugin.") or not ctx.approvals.requires_approval(action):
                return f"Action {action!r} cannot be requested here.", True
            res = await ctx.request_approval(action, dict(args.get("payload") or {}),
                                             summary=str(args.get("summary", action)),
                                             requested_by=self.name, task_id=task.id)
            return (f"Approval #{res.approval.id} requested. The action runs only if the owner approves; "
                    "do not assume it happened."), False
        if name in plugin_tools:
            plugin, spec = plugin_tools[name]
            if spec.write:
                action = PluginRegistry.action_name(plugin, spec.name)
                res = await ctx.request_approval(action, args, summary=f"{plugin}.{spec.name}: {json.dumps(args)[:300]}",
                                                 requested_by=self.name, task_id=task.id)
                return f"Approval #{res.approval.id} requested; not done yet.", False
            out = spec.handler(args)
            if hasattr(out, "__await__"):
                out = await out
            return str(out), False
        return f"Unknown tool {name!r}.", True

    async def run(self, task: Task, ctx: WorkerContext) -> WorkerOutcome:
        settings = ctx.settings
        owner = settings.app.owner_name
        system = SYSTEM_PROMPT.format(owner=owner, today=utcnow().astimezone(settings.tz).strftime("%A %Y-%m-%d"))
        notes = ctx.memory.context_for(f"{task.title} {task.description}",
                                       settings.memory.context_notes, settings.memory.context_max_chars)
        prompt = f"Task #{task.id}: {task.title}\n\n{task.description}"
        if task.deadline:
            prompt += f"\n\nDeadline: {task.deadline}"
        if notes:
            prompt += f"\n\nPossibly relevant notes:\n{notes}"
        tools, plugin_tools = self._tools(ctx)
        messages: list[dict] = [{"role": "user", "content": prompt}]

        for _ in range(settings.workers.max_tool_turns):
            res = await ctx.llm.call(tier=task.tier, system=system, messages=messages, tools=tools,
                                     agent=self.name, purpose="task", task_id=task.id,
                                     essential=task.essential, cache=True)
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
                        out, is_error = await self._run_tool(use.name, args, task, ctx, plugin_tools)
                    except Exception as exc:
                        log.exception("tool failed", extra={"task_id": task.id, "tool": use.name})
                        out, is_error = f"Tool error: {exc}", True
                results.append({"type": "tool_result", "tool_use_id": use.id,
                                "content": out[:8000], "is_error": is_error})
            if question:
                return WorkerOutcome("needs_input", question)
            messages.append({"role": "user", "content": results})

        return WorkerOutcome("failed", f"Stopped after {settings.workers.max_tool_turns} tool rounds "
                                       "without a final answer.")
