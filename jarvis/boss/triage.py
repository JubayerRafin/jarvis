"""Triage: the boss reads each message on the cheapest model and decides
whether to answer, create a task, or ask one clarifying question."""

from __future__ import annotations

import json
from datetime import date
from typing import Literal

from pydantic import BaseModel, ValidationError

ACTIONS = ("answer", "task", "clarify", "answer_question")

SYSTEM_PROMPT = """You are the boss agent of {owner}'s personal agent system. You read each message from {owner} and decide what happens next. {owner} does not chat much: keep replies short and concrete.

Choose exactly one action:
- "answer": a quick reply needs no real work (a greeting, a fact already in the notes, a yes/no). Put the reply in "reply".
- "task": anything that needs work, such as writing, research, planning, coding, analysis or drafting. Write a complete, self-contained "description" a worker can act on without seeing this chat, a short "title", the "kind", the "priority" and the "deadline". Put a one-line acknowledgement in "reply".
- "clarify": a task where a key detail is missing and a reasonable assumption would likely be wrong. Ask ONE short question in "reply", and still fill title, description and kind with what you know. Prefer a sensible assumption over a question when the risk is low.
- "answer_question": the message answers one of the open questions listed in the prompt. Set "answers_task_id" to that task's number.

For "task" and "clarify", also choose the "agent" who does the work:
{agents}
Schedule work (adding events, deadlines, reminders, checking the calendar) is kind "routine".

Kinds, cheapest first: {kinds}. Pick the cheapest kind that will do the job well. Use coding, research, paper or hard only when the work truly needs deep reasoning.
Never claim that anything was sent, published, deleted or bought. Actions outside the system need {owner}'s approval.
For unused fields use an empty string, and 0 for answers_task_id. Deadlines use YYYY-MM-DD.
Times are {tz} local time."""


class TriageResult(BaseModel):
    action: Literal["answer", "task", "clarify", "answer_question"]
    reply: str
    title: str
    description: str
    kind: str
    priority: Literal["high", "normal", "low"]
    deadline: str
    answers_task_id: int
    agent: str = "general"

    @property
    def priority_number(self) -> int:
        return {"high": 1, "normal": 2, "low": 3}[self.priority]

    @property
    def deadline_iso(self) -> str | None:
        try:
            return date.fromisoformat(self.deadline.strip()).isoformat() if self.deadline.strip() else None
        except ValueError:
            return None


class TriageError(Exception):
    pass


def output_format(kinds: list[str], agents: list[str]) -> dict:
    string = {"type": "string"}
    return {"type": "json_schema", "schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(ACTIONS)},
            "reply": string,
            "title": string,
            "description": string,
            "kind": {"type": "string", "enum": kinds},
            "priority": {"type": "string", "enum": ["high", "normal", "low"]},
            "deadline": string,
            "answers_task_id": {"type": "integer"},
            "agent": {"type": "string", "enum": agents},
        },
        "required": ["action", "reply", "title", "description", "kind", "priority", "deadline",
                     "answers_task_id", "agent"],
        "additionalProperties": False,
    }}


def build_prompt(message: str, *, today: str, notes: str, open_questions: str, owner: str) -> str:
    return (f"Now: {today}\n\nRelevant notes:\n{notes or '(none)'}\n\n"
            f"Open questions waiting for {owner}:\n{open_questions or '(none)'}\n\n"
            f"Message from {owner}:\n{message}")


def parse(text: str, stop_reason: str | None) -> TriageResult:
    if stop_reason == "refusal":
        raise TriageError("The model declined that request.")
    try:
        return TriageResult.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise TriageError("I could not read that request. Please rephrase it.") from exc
