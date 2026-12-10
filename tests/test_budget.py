from datetime import datetime, timezone

import pytest

from jarvis.core.budget import BudgetBlocked, BudgetGate
from jarvis.core.llm import LLMClient
from jarvis.core.router import ModelRouter, TokenUsage
from tests.conftest import spend
from tests.fakes import Clock, FakeBackend, text_response


@pytest.fixture
def budget(db, settings, clock):
    return BudgetGate(db, settings.budget, settings.tz, clock)


def test_warns_once_at_70_and_90_percent(budget):
    spend(budget, 69.0)
    assert budget.pending_alerts() == []
    spend(budget, 2.0)                      # 71%
    assert budget.pending_alerts() == [0.7]
    assert budget.pending_alerts() == []    # not repeated
    spend(budget, 20.0)                     # 91%
    assert budget.pending_alerts() == [0.9]
    assert budget.pending_alerts() == []


def test_jump_past_both_thresholds_fires_both(budget):
    spend(budget, 95.0)
    assert budget.pending_alerts() == [0.7, 0.9]


def test_normal_work_allowed(budget):
    d = budget.check(worst_case_usd=0.3, typical_usd=0.05)
    assert d.allowed and not d.needs_approval


def test_ask_before_expensive_task(budget):
    d = budget.check(worst_case_usd=1.0, typical_usd=0.6)
    assert d.allowed and d.needs_approval
    assert not budget.check(worst_case_usd=1.0, typical_usd=0.6, essential=True).needs_approval


def test_non_essential_blocked_near_cap(budget):
    spend(budget, 97.5)                     # reserve floor is 98.0
    assert not budget.check(worst_case_usd=1.0).allowed
    assert budget.check(worst_case_usd=1.0, essential=True).allowed


def test_hard_stop_at_cap(budget):
    spend(budget, 99.9)
    assert not budget.check(worst_case_usd=0.2, essential=True).allowed
    spend(budget, 0.1)
    d = budget.check(worst_case_usd=0.0001, essential=True)
    assert not d.allowed and "cap" in d.reason


def test_spend_is_per_calendar_month(db, settings):
    clock = Clock(datetime(2026, 11, 30, 12, tzinfo=timezone.utc))
    budget = BudgetGate(db, settings.budget, settings.tz, clock)
    spend(budget, 99.0)
    assert budget.spent() == 99.0
    clock.advance(days=1)                   # December
    assert budget.spent() == 0.0
    assert budget.check(worst_case_usd=1.0).allowed


def test_breakdown_by_agent_and_model(budget):
    spend(budget, 1.0, agent="boss", model="claude-haiku-5-5")
    spend(budget, 2.0, agent="general", model="claude-opus-5-5")
    b = budget.breakdown()
    assert b["spent"] == 3.0
    assert {r["name"]: r["cost"] for r in b["by_agent"]} == {"general": 2.0, "boss": 1.0}
    assert b["by_model"][0]["name"] == "claude-opus-5-5"


def test_record_call_updates_task(services):
    t = services.queue.create("a", "x")
    services.budget.record_call(agent="general", purpose="task", requested_model="claude-haiku-5-5",
                                model="claude-haiku-5-5", usage=TokenUsage(1000, 200, 50, 300),
                                cost_usd=0.01, task_id=t.id)
    t = services.queue.get(t.id)
    assert (t.cost_usd, t.input_tokens, t.output_tokens, t.models_used) == \
        (0.01, 1350, 200, "claude-haiku-5-5")


async def test_llm_client_blocks_before_calling_api(budget, settings):
    backend = FakeBackend()
    backend.work.append(text_response("should not be used"))
    llm = LLMClient(backend, ModelRouter(settings), budget)
    spend(budget, 100.0)
    with pytest.raises(BudgetBlocked):
        await llm.call(tier="cheap", messages=[{"role": "user", "content": "hi"}],
                       agent="general", purpose="task")
    assert backend.calls == []


async def test_llm_client_records_cost_and_sends_config(budget, settings):
    backend = FakeBackend()
    backend.work.append(text_response("hello", model="claude-opus-5-5",
                                      input_tokens=10_000, output_tokens=2_000))
    llm = LLMClient(backend, ModelRouter(settings), budget)
    res = await llm.call(tier="strong", messages=[{"role": "user", "content": "hi"}],
                         agent="general", purpose="task", cache=True)
    assert res.text == "hello" and res.cost_usd == pytest.approx(0.08)
    assert budget.spent() == pytest.approx(0.08)
    call = backend.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"] == {"effort": "high"}
    assert call["fallback"] == "default"
    assert call["cache_control"] == {"type": "ephemeral"}
    assert "thinking" not in call   # adaptive thinking is the default on these models
