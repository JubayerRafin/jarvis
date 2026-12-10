"""Test doubles: a fake model backend and a fake Telegram notifier.
No API key or network is needed."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from typing import Any, Callable


def usage(input_tokens=1000, output_tokens=200, cache_write=0, cache_read=0) -> NS:
    return NS(input_tokens=input_tokens, output_tokens=output_tokens,
              cache_creation_input_tokens=cache_write, cache_read_input_tokens=cache_read)


def text_response(text: str, model: str = "claude-haiku-5-5", stop_reason: str = "end_turn",
                  **usage_kwargs) -> NS:
    return NS(content=[NS(type="text", text=text)], usage=usage(**usage_kwargs),
              model=model, stop_reason=stop_reason)


def tool_response(name: str, tool_input: dict, tool_id: str = "toolu_1",
                  model: str = "claude-haiku-5-5", **usage_kwargs) -> NS:
    return NS(content=[NS(type="tool_use", id=tool_id, name=name, input=tool_input)],
              usage=usage(**usage_kwargs), model=model, stop_reason="tool_use")


def triage_json(action="task", reply="On it.", title="Summarise notes",
                description="Summarise my notes on TransformX.", kind="routine",
                priority="normal", deadline="", answers_task_id=0, agent="general") -> str:
    return json.dumps(dict(action=action, reply=reply, title=title, description=description,
                           kind=kind, priority=priority, deadline=deadline,
                           answers_task_id=answers_task_id, agent=agent))


def is_triage(kwargs: dict) -> bool:
    return "format" in (kwargs.get("output_config") or {})


class FakeBackend:
    """Replies with scripted responses: one queue for triage, one for workers."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.triage: list[Any] = []
        self.work: list[Any] = []

    async def create(self, *, fallback: str | None = None, **kwargs: Any) -> Any:
        self.calls.append({"fallback": fallback, **kwargs})
        queue = self.triage if is_triage(kwargs) else self.work
        if not queue:
            raise AssertionError(f"unexpected model call: {kwargs.get('model')}")
        item = queue.pop(0)
        return item(kwargs) if callable(item) else item


class FakeNotifier:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self._next_id = 100

    async def send(self, text: str, *, buttons=None) -> int:
        self._next_id += 1
        self.messages.append({"id": self._next_id, "text": text, "buttons": buttons})
        return self._next_id

    @property
    def texts(self) -> list[str]:
        return [m["text"] for m in self.messages]

    @property
    def last(self) -> dict[str, Any]:
        return self.messages[-1]


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta) -> None:
        self.now += timedelta(**delta)
