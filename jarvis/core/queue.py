"""Durable task queue backed by SQLite.

Every task has an ID, owner agent, status, priority, deadline, cost and
result. Agents work task-and-stop: a worker claims one task, runs it, and
records the outcome. Tasks left 'running' by a crash are re-queued on start.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime
from typing import Callable, Iterable

from ..timeutil import iso, utcnow
from .db import Database

STATUSES = (
    "queued", "running", "needs_input", "awaiting_approval",
    "blocked_budget", "done", "failed", "cancelled",
)
OPEN_STATUSES = ("queued", "running", "needs_input", "awaiting_approval", "blocked_budget")
TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "cancelled", "awaiting_approval", "blocked_budget"}),
    "running": frozenset({"done", "failed", "needs_input", "awaiting_approval",
                          "blocked_budget", "queued", "cancelled"}),
    "needs_input": frozenset({"queued", "cancelled"}),
    "awaiting_approval": frozenset({"queued", "cancelled"}),
    "blocked_budget": frozenset({"queued", "cancelled"}),
    "failed": frozenset({"queued"}),
    "done": frozenset(),
    "cancelled": frozenset(),
}
PRIORITY_NAMES = {1: "high", 2: "normal", 3: "low"}
RETIERABLE = ("queued", "needs_input", "blocked_budget", "failed")
_UPDATABLE = {
    "status", "result", "error", "question", "question_message_id", "description",
    "started_at", "finished_at", "cost_approved", "estimated_cost_usd", "tier",
}


class TaskNotFound(LookupError):
    pass


class InvalidTransition(ValueError):
    pass


@dataclass
class Task:
    id: int
    title: str
    description: str
    owner_agent: str
    status: str
    priority: int
    tier: str
    kind: str
    essential: bool
    cost_approved: bool
    deadline: str | None
    estimated_cost_usd: float | None
    cost_usd: float
    input_tokens: int
    output_tokens: int
    models_used: str
    question: str | None
    question_message_id: int | None
    result: str | None
    error: str | None
    attempts: int
    created_at: str
    updated_at: str
    started_at: str | None
    finished_at: str | None

    @classmethod
    def from_row(cls, row) -> "Task":
        data = {f.name: row[f.name] for f in fields(cls)}
        data["essential"] = bool(data["essential"])
        data["cost_approved"] = bool(data["cost_approved"])
        return cls(**data)


class TaskQueue:
    def __init__(self, db: Database, now: Callable[[], datetime] = utcnow) -> None:
        self.db = db
        self._now = now

    def _ts(self) -> str:
        return iso(self._now())

    # ---- create and read -------------------------------------------------
    def create(self, title: str, description: str, *, owner_agent: str = "general",
               priority: int = 2, tier: str = "cheap", kind: str = "routine",
               deadline: str | None = None, essential: bool = False,
               estimated_cost_usd: float | None = None, status: str = "queued",
               question: str | None = None, cost_approved: bool = False) -> Task:
        if status not in ("queued", "needs_input"):
            raise ValueError("new tasks start as 'queued' or 'needs_input'")
        if priority not in PRIORITY_NAMES:
            raise ValueError("priority must be 1 (high), 2 (normal) or 3 (low)")
        now = self._ts()
        cur = self.db.execute(
            "INSERT INTO tasks (title, description, owner_agent, status, priority, tier, kind,"
            " essential, deadline, estimated_cost_usd, question, cost_approved, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (title.strip()[:200] or "Untitled task", description, owner_agent, status, priority,
             tier, kind, int(essential), deadline, estimated_cost_usd, question, int(cost_approved), now, now),
        )
        task_id = cur.lastrowid
        self.event(task_id, "created", f"status={status} tier={tier} owner={owner_agent}")
        return self.get(task_id)

    def find(self, task_id: int) -> Task | None:
        row = self.db.query_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
        return Task.from_row(row) if row else None

    def get(self, task_id: int) -> Task:
        task = self.find(task_id)
        if task is None:
            raise TaskNotFound(f"Task #{task_id} not found")
        return task

    def list(self, statuses: Iterable[str] | None = None, limit: int = 20) -> list[Task]:
        if statuses:
            statuses = list(statuses)
            marks = ",".join("?" * len(statuses))
            rows = self.db.query(
                f"SELECT * FROM tasks WHERE status IN ({marks}) ORDER BY id DESC LIMIT ?",
                (*statuses, limit),
            )
        else:
            rows = self.db.query("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,))
        return [Task.from_row(r) for r in rows]

    def with_deadlines(self, until_date: str) -> list[Task]:
        """Open tasks with a deadline on or before `until_date` (YYYY-MM-DD)."""
        marks = ",".join("?" * len(OPEN_STATUSES))
        rows = self.db.query(
            f"SELECT * FROM tasks WHERE deadline IS NOT NULL AND deadline <= ? AND status IN ({marks})"
            " ORDER BY deadline, priority, id",
            (until_date, *OPEN_STATUSES),
        )
        return [Task.from_row(r) for r in rows]

    def find_by_question_message(self, message_id: int) -> Task | None:
        row = self.db.query_one(
            "SELECT * FROM tasks WHERE question_message_id = ? AND status = 'needs_input'",
            (message_id,),
        )
        return Task.from_row(row) if row else None

    # ---- state changes ---------------------------------------------------
    def claim_next(self) -> Task | None:
        """Atomically move the most urgent queued task to 'running'."""
        now = self._ts()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM tasks WHERE status = 'queued' ORDER BY priority ASC,"
                " CASE WHEN deadline IS NULL THEN 1 ELSE 0 END, deadline ASC, id ASC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE tasks SET status = 'running', started_at = ?, updated_at = ?,"
                " attempts = attempts + 1 WHERE id = ?",
                (now, now, row["id"]),
            )
        self.event(row["id"], "running")
        return self.get(row["id"])

    def transition(self, task_id: int, new_status: str, detail: str = "", **values) -> Task:
        if new_status not in STATUSES:
            raise ValueError(f"unknown status {new_status!r}")
        bad = set(values) - _UPDATABLE
        if bad:
            raise ValueError(f"cannot update fields {sorted(bad)}")
        task = self.get(task_id)
        if new_status not in TRANSITIONS[task.status]:
            raise InvalidTransition(f"Task #{task_id} cannot go from {task.status} to {new_status}")
        values["status"] = new_status
        if new_status in ("done", "failed", "cancelled"):
            values.setdefault("finished_at", self._ts())
        sets = ", ".join(f"{k} = ?" for k in values)
        cur = self.db.execute(
            f"UPDATE tasks SET {sets}, updated_at = ? WHERE id = ? AND status = ?",
            (*values.values(), self._ts(), task_id, task.status),
        )
        if cur.rowcount != 1:
            raise InvalidTransition(f"Task #{task_id} changed while updating; try again")
        self.event(task_id, new_status, detail)
        return self.get(task_id)

    def complete(self, task_id: int, result: str) -> Task:
        return self.transition(task_id, "done", result=result)

    def fail(self, task_id: int, error: str) -> Task:
        return self.transition(task_id, "failed", detail=error[:500], error=error)

    def ask(self, task_id: int, question: str) -> Task:
        return self.transition(task_id, "needs_input", question=question)

    def set_question_message(self, task_id: int, message_id: int) -> None:
        self.db.execute("UPDATE tasks SET question_message_id = ? WHERE id = ?", (message_id, task_id))

    def answer(self, task_id: int, answer: str) -> Task:
        task = self.get(task_id)
        if task.status != "needs_input":
            raise InvalidTransition(f"Task #{task_id} is not waiting for an answer")
        description = f"{task.description}\n\nClarification\nQ: {task.question}\nA: {answer}"
        return self.transition(task_id, "queued", detail="answered", description=description,
                               question=None, question_message_id=None)

    def cancel(self, task_id: int) -> Task:
        return self.transition(task_id, "cancelled")

    def retry(self, task_id: int) -> Task:
        return self.transition(task_id, "queued", detail="retry", error=None)

    def approve_cost(self, task_id: int) -> Task:
        return self.transition(task_id, "queued", detail="cost approved", cost_approved=1)

    def set_tier(self, task_id: int, tier: str, estimated_cost_usd: float | None = None) -> Task:
        """Change a task's model tier before it runs. A previous cost approval
        no longer applies, so it is cleared."""
        task = self.get(task_id)
        if task.status == "awaiting_approval":
            raise InvalidTransition(f"Task #{task_id} is waiting for a cost approval. "
                                    "Reject that approval first, then change the tier.")
        if task.status not in RETIERABLE:
            raise InvalidTransition(f"Task #{task_id} is {task.status}; the tier can only change "
                                    "while it is queued, waiting for input, blocked or failed.")
        cur = self.db.execute(
            "UPDATE tasks SET tier = ?, estimated_cost_usd = ?, cost_approved = 0, updated_at = ?"
            " WHERE id = ? AND status = ?",
            (tier, estimated_cost_usd, self._ts(), task_id, task.status),
        )
        if cur.rowcount != 1:
            raise InvalidTransition(f"Task #{task_id} changed while updating; try again")
        self.event(task_id, "tier", f"{task.tier} -> {tier}")
        return self.get(task_id)

    def delete(self, task_id: int) -> None:
        self.get(task_id)
        self.db.execute("DELETE FROM tasks WHERE id = ?", (task_id,))

    def recover_interrupted(self) -> list[int]:
        """Re-queue tasks left 'running' by a crash or restart."""
        rows = self.db.query("SELECT id FROM tasks WHERE status = 'running'")
        ids = [r["id"] for r in rows]
        for task_id in ids:
            self.transition(task_id, "queued", detail="re-queued after restart")
        return ids

    # ---- audit trail -----------------------------------------------------
    def event(self, task_id: int, event: str, detail: str = "") -> None:
        self.db.execute(
            "INSERT INTO task_events (task_id, event, detail, created_at) VALUES (?,?,?,?)",
            (task_id, event, detail, self._ts()),
        )

    def events(self, task_id: int) -> list[dict]:
        rows = self.db.query(
            "SELECT event, detail, created_at FROM task_events WHERE task_id = ? ORDER BY id",
            (task_id,),
        )
        return [dict(r) for r in rows]
