"""Model calls. Every call passes the budget gate first and is recorded with
its model, tokens and cost afterwards. Nothing else talks to the API."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

from .budget import BudgetBlocked, BudgetGate
from .router import ModelRouter, TokenUsage, estimate_tokens

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMBackend(Protocol):
    async def create(self, *, fallback: str | None = None, **kwargs: Any) -> Any: ...


class AnthropicBackend:
    """Real backend: the official Anthropic SDK."""

    def __init__(self, api_key: str, timeout: float = 600.0, max_retries: int = 2) -> None:
        import anthropic

        self.client = anthropic.AsyncAnthropic(api_key=api_key, timeout=timeout, max_retries=max_retries)

    async def create(self, *, fallback: str | None = None, **kwargs: Any) -> Any:
        if fallback:
            # Server-side refusal fallback: a declined request is re-run on
            # Anthropic's recommended fallback model inside the same call.
            return await self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks=fallback, **kwargs)
        return await self.client.messages.create(**kwargs)


@dataclass
class LLMResult:
    response: Any
    text: str
    model: str
    usage: TokenUsage
    cost_usd: float
    stop_reason: str | None
    searches: int = 0
    container_id: str | None = None


def response_text(response: Any) -> str:
    return "".join(getattr(b, "text", "") for b in response.content if getattr(b, "type", None) == "text").strip()


def echo_content(response: Any) -> list:
    """Assistant content to send back on the next turn. After a fallback,
    model-internal blocks before the last fallback marker must be dropped."""
    blocks = list(response.content)
    markers = [i for i, b in enumerate(blocks) if getattr(b, "type", None) == "fallback"]
    if not markers:
        return blocks
    cut = markers[-1]
    drop = {"thinking", "redacted_thinking", "tool_use", "server_tool_use"}
    return [b for i, b in enumerate(blocks) if i >= cut or getattr(b, "type", None) not in drop]


def _searches(response: Any) -> int:
    server = getattr(response.usage, "server_tool_use", None)
    return int(getattr(server, "web_search_requests", 0) or 0) if server is not None else 0


def _max_searches(tools: list[dict] | None) -> int:
    """Worst-case number of paid searches one call can make."""
    return sum(int(t.get("max_uses", 10)) for t in tools or []
               if str(t.get("type", "")).startswith("web_search"))


def _usage(response: Any) -> TokenUsage:
    u = response.usage
    return TokenUsage(
        input_tokens=int(getattr(u, "input_tokens", 0) or 0),
        output_tokens=int(getattr(u, "output_tokens", 0) or 0),
        cache_write_tokens=int(getattr(u, "cache_creation_input_tokens", 0) or 0),
        cache_read_tokens=int(getattr(u, "cache_read_input_tokens", 0) or 0),
    )


class LLMClient:
    def __init__(self, backend: LLMBackend, router: ModelRouter, budget: BudgetGate) -> None:
        self.backend = backend
        self.router = router
        self.budget = budget

    async def call(self, *, tier: str, messages: list[dict], agent: str, purpose: str,
                   system: str | None = None, tools: list[dict] | None = None,
                   output_format: dict | None = None, task_id: int | None = None,
                   essential: bool = False, cache: bool = False,
                   container: str | None = None) -> LLMResult:
        spec = self.router.spec(tier)
        input_estimate = estimate_tokens(system, messages, tools, output_format)
        worst = self.router.worst_case_cost(tier, input_estimate) + self.router.search_cost(_max_searches(tools))
        decision = self.budget.check(worst_case_usd=worst, essential=essential, agent=agent)
        if not decision.allowed:
            log.warning("model call blocked by budget", extra={
                "task_id": task_id, "agent": agent, "purpose": purpose, "reason": decision.reason})
            raise BudgetBlocked(decision)

        kwargs: dict[str, Any] = {"model": spec.model, "max_tokens": spec.max_tokens, "messages": messages}
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        output_config: dict[str, Any] = {}
        if spec.effort:
            output_config["effort"] = spec.effort
        if output_format:
            output_config["format"] = output_format
        if output_config:
            kwargs["output_config"] = output_config
        if cache:
            kwargs["cache_control"] = {"type": "ephemeral"}
        if container:
            kwargs["container"] = container

        response = await self.backend.create(fallback=spec.refusal_fallback, **kwargs)
        usage = _usage(response)
        served = getattr(response, "model", None) or spec.model
        searches = _searches(response)
        cost = round(self.router.billed_cost(spec.model, served, usage) + self.router.search_cost(searches), 6)
        self.budget.record_call(agent=agent, purpose=purpose, requested_model=spec.model,
                                model=served, usage=usage, cost_usd=cost, task_id=task_id)
        log.info("model call", extra={
            "task_id": task_id, "agent": agent, "purpose": purpose, "model": served,
            "input_tokens": usage.prompt_tokens, "output_tokens": usage.output_tokens,
            "cost_usd": cost, "searches": searches, "stop_reason": getattr(response, "stop_reason", None)})
        container_obj = getattr(response, "container", None)
        return LLMResult(response=response, text=response_text(response), model=served,
                         usage=usage, cost_usd=cost, stop_reason=getattr(response, "stop_reason", None),
                         searches=searches, container_id=getattr(container_obj, "id", None))
