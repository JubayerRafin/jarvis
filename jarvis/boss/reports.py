"""Short, concrete report formatting. Every task report shows its price."""

from __future__ import annotations

from ..core.approval import Approval
from ..core.queue import PRIORITY_NAMES, Task
from ..core.router import short_model
from .notifier import Buttons


def usd(x: float | None) -> str:
    if x is None:
        return "n/a"
    return f"${x:.4f}" if x < 0.01 else f"${x:.2f}"


def tokens(n: int) -> str:
    return str(n) if n < 1000 else f"{n / 1000:.1f}K"


def models(task: Task) -> str:
    used = [short_model(m) for m in task.models_used.split(",") if m]
    return "+".join(used) or "no model"


def cost_line(task: Task) -> str:
    return (f"{models(task)} · {tokens(task.input_tokens)} in / {tokens(task.output_tokens)} out"
            f" · {usd(task.cost_usd)}")


def task_report(task: Task, spent: float, cap: float) -> str:
    icon = {"done": "✅", "failed": "❌"}.get(task.status, "ℹ️")
    body = task.result if task.status == "done" else (task.error or "")
    return (f"{icon} #{task.id} {task.title}\n"
            f"{cost_line(task)} · month {usd(spent)}/{usd(cap)}\n\n{body}").strip()


def task_line(task: Task) -> str:
    extra = f" · {usd(task.cost_usd)}" if task.cost_usd else ""
    deadline = f" · due {task.deadline}" if task.deadline else ""
    return f"#{task.id} [{task.status}] {task.title}{deadline}{extra}"


def task_detail(task: Task, events: list[dict]) -> str:
    lines = [
        f"#{task.id} {task.title}",
        f"Status: {task.status} · owner: {task.owner_agent} · priority: {PRIORITY_NAMES[task.priority]}",
        f"Kind: {task.kind} · tier: {task.tier} · est {usd(task.estimated_cost_usd)}",
        f"Cost: {cost_line(task)}",
    ]
    if task.deadline:
        lines.append(f"Deadline: {task.deadline}")
    if task.question:
        lines.append(f"Question: {task.question}")
    if task.error:
        lines.append(f"Error: {task.error[:300]}")
    lines.append("History: " + ", ".join(f"{e['event']}@{e['created_at'][11:16]}" for e in events[-8:]))
    return "\n".join(lines)


RISK_WORDS = {"irreversible": "can't be undone", "outward": "goes public", "spend": "costs money",
              "sensitive": "changes your calendar"}


def approval_text(a: Approval) -> str:
    who = a.requested_by.split(" ")[0]
    who = {"boss": "JARVIS", "general": "Assistant", "schedule": "Calendar", "devteam": "Dev team"}.get(who, who.title())
    return (f"🔐 Approval #{a.id} needs your OK · {RISK_WORDS.get(a.risk, a.risk)}\n{a.summary}\n"
            f"Asked by {who}. Expires {a.expires_at[:16].replace('T', ' ')} UTC.")


def approval_buttons(approval_id: int) -> Buttons:
    return [("✅ Approve", f"appr:{approval_id}:yes"), ("✖️ Reject", f"appr:{approval_id}:no")]


def budget_alert(threshold: float, spent: float, cap: float, forecast: float) -> str:
    return (f"⚠️ Budget {int(threshold * 100)}% used: {usd(spent)} of {usd(cap)} this month. "
            f"Forecast {usd(forecast)}.")


def spend_report(b: dict, forecast: float) -> str:
    lines = [f"💰 {b['month']}: {usd(b['spent'])} of {usd(b['cap'])} "
             f"({b['spent'] / b['cap'] * 100:.1f}%) · forecast {usd(forecast)}"]
    if b["by_agent"]:
        lines.append("By agent: " + ", ".join(
            f"{r['name']} {usd(r['cost'])}" + (f"/{usd(r['cap'])}" if r.get("cap") else "")
            for r in b["by_agent"]))
    if b["by_model"]:
        lines.append("By model: " + ", ".join(
            f"{short_model(r['name'])} {usd(r['cost'])} ({r['calls']} calls)" for r in b["by_model"]))
    return "\n".join(lines)
