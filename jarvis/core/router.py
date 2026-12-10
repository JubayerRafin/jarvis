"""Model router: picks a model tier for each job and does the cost math.

Model names and prices come from config.toml, so models can change without
code edits. Costs are USD; prices are USD per million tokens.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any

from ..config import ModelPrice, ModelTier, Settings


class UnknownModelError(KeyError):
    pass


_OVERRIDE = re.compile(r"^\s*use\s+([A-Za-z0-9_.-]+)\b[\s:,.-]*(.*)$", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0

    @property
    def prompt_tokens(self) -> int:
        return self.input_tokens + self.cache_write_tokens + self.cache_read_tokens


def estimate_tokens(*parts: Any) -> int:
    """Rough token estimate for budgeting (about 3.5 characters per token)."""
    chars = 0
    for part in parts:
        if part is None:
            continue
        chars += len(part) if isinstance(part, str) else len(json.dumps(part, default=str))
    return math.ceil(chars / 3.5) + 50


class ModelRouter:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def tier_for_kind(self, kind: str) -> str:
        return self.settings.router.kind_to_tier.get(kind, self.settings.router.default_tier)

    @property
    def triage_tier(self) -> str:
        return self.settings.router.triage_tier

    def resolve_tier(self, word: str) -> str | None:
        """A tier name ("strong") or a model alias ("opus") -> tier, else None."""
        w = word.strip().lower()
        if w in self.settings.models:
            return w
        return self.settings.router.aliases.get(w)

    def split_override(self, text: str) -> tuple[str | None, str]:
        """Detect a leading "use <alias>" in a message, e.g. "use opus: ...".
        Only model aliases count here, so ordinary phrases such as
        "use cheap flights" are not mistaken for an override."""
        match = _OVERRIDE.match(text)
        if match:
            tier = self.settings.router.aliases.get(match.group(1).lower())
            if tier:
                return tier, match.group(2).strip()
        return None, text

    def tier_for_role(self, agent: str, role: str, default: str | None = None) -> str:
        """Model tier for one role inside a multi-role worker, from config."""
        cfg = self.settings.agents.get(agent)
        if cfg and role in cfg.roles:
            return cfg.roles[role]
        return default or self.settings.router.default_tier

    def tier_names(self) -> str:
        names = [t for t in self.settings.models if t != self.settings.router.triage_tier]
        return ", ".join(names + list(self.settings.router.aliases))

    def spec(self, tier: str) -> ModelTier:
        try:
            return self.settings.models[tier]
        except KeyError as exc:
            raise UnknownModelError(f"unknown model tier {tier!r}") from exc

    def price(self, model: str) -> ModelPrice:
        try:
            return self.settings.prices[model]
        except KeyError as exc:
            raise UnknownModelError(f"no price configured for model {model!r}") from exc

    def cost(self, model: str, usage: TokenUsage) -> float:
        p = self.price(model)
        in_rate, out_rate = p.input, p.output
        write_rate, read_rate = p.cache_write, p.cache_read
        if (p.long_context_threshold and usage.prompt_tokens > p.long_context_threshold
                and p.long_input is not None and p.long_output is not None):
            factor = p.long_input / p.input if p.input else 1.0
            in_rate, out_rate = p.long_input, p.long_output
            write_rate, read_rate = write_rate * factor, read_rate * factor
        total = (usage.input_tokens * in_rate + usage.output_tokens * out_rate
                 + usage.cache_write_tokens * write_rate + usage.cache_read_tokens * read_rate)
        return round(total / 1_000_000, 6)

    def billed_cost(self, requested_model: str, served_model: str | None, usage: TokenUsage) -> float:
        """Cost of a call. If a fallback model served it, bill at the higher
        of the two prices so the budget never under-counts."""
        costs = [self.cost(requested_model, usage)]
        if served_model and served_model != requested_model:
            if served_model in self.settings.prices:
                costs.append(self.cost(served_model, usage))
            else:
                costs.append(max(self.cost(m, usage) for m in self.settings.prices))
        return max(costs)

    def search_cost(self, searches: int) -> float:
        return round(searches * self.settings.tool_prices.web_search_per_1000 / 1000, 6)

    def worst_case_cost(self, tier: str, input_tokens: int, max_tokens: int | None = None) -> float:
        spec = self.spec(tier)
        usage = TokenUsage(input_tokens=input_tokens, output_tokens=max_tokens or spec.max_tokens)
        return self.cost(spec.model, usage)

    def estimate_task_cost(self, tier: str, input_tokens: int) -> float:
        """Typical cost of a task: a few calls that each re-read the prompt."""
        spec = self.spec(tier)
        usage = TokenUsage(
            input_tokens=input_tokens * spec.typical_calls,
            output_tokens=spec.typical_output_tokens * spec.typical_calls,
        )
        return self.cost(spec.model, usage)


def short_model(model: str) -> str:
    return model.removeprefix("claude-")
