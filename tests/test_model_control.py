"""Model override, /tier, per-role tiers and per-agent monthly caps."""

import tomllib

import pytest
from pydantic import ValidationError

from jarvis.config import Settings
from jarvis.core.budget import BudgetGate
from jarvis.core.queue import InvalidTransition
from jarvis.core.router import ModelRouter
from tests.conftest import ROOT, spend
from tests.fakes import text_response, triage_json


def raw_config() -> dict:
    with open(ROOT / "config.toml", "rb") as f:
        return tomllib.load(f)


@pytest.mark.parametrize("message, tier, body", [
    ("use opus: check novelty of my idea", "strong", "check novelty of my idea"),
    ("Use Sonnet draft the abstract", "standard", "draft the abstract"),
    ("USE HAIKU, list my tasks", "cheap", "list my tasks"),
    ("use opus", "strong", ""),
])
def test_override_detected(settings, message, tier, body):
    assert ModelRouter(settings).split_override(message) == (tier, body)


@pytest.mark.parametrize("message", [
    "use cheap flights to Seoul",       # tier names are not message overrides
    "user opus is a word",
    "please use opus for this",         # must be at the start
    "use gpt-9: hello",
])
def test_no_override(settings, message):
    assert ModelRouter(settings).split_override(message) == (None, message)


async def test_forced_model_overrides_router(services, backend, notifier):
    backend.triage.append(text_response(triage_json(kind="routine", title="Abstract")))
    await services.boss.handle_message("use opus: draft the abstract")
    task = services.queue.get(1)
    assert task.tier == "strong"
    assert "opus-5-5 (your choice)" in notifier.texts[-1]
    # The override words are not sent to triage.
    assert "use opus" not in backend.calls[0]["messages"][0]["content"]


async def test_forced_model_turns_quick_answer_into_task(services, backend):
    backend.triage.append(text_response(triage_json(action="answer", reply="4", title="", description="")))
    await services.boss.handle_message("use sonnet what is 2+2")
    task = services.queue.get(1)
    assert task.tier == "standard" and task.description == "what is 2+2"


async def test_override_without_task_asks_for_one(services, backend, notifier):
    await services.boss.handle_message("use opus")
    assert "Add the task" in notifier.texts[-1] and backend.calls == []


async def test_forced_opus_still_needs_cost_approval(services, backend, notifier):
    services.settings.budget.ask_above_usd = 0.01
    backend.triage.append(text_response(triage_json(kind="routine")))
    await services.boss.handle_message("use opus: summarise")
    await services.pool.run_once()
    assert services.queue.get(1).status == "awaiting_approval"


def test_tier_command(services):
    services.queue.create("job", "do the job")
    assert "opus-5-5" in services.boss.set_tier(1, "opus")
    task = services.queue.get(1)
    assert task.tier == "strong" and task.estimated_cost_usd > 0
    assert "sonnet-5-5" in services.boss.set_tier(1, "standard")
    assert services.boss.set_tier(1, "gpt").startswith("Usage")
    assert services.boss.set_tier(1, "triage").startswith("Usage")
    assert [e["event"] for e in services.queue.events(1)].count("tier") == 2


def test_tier_change_clears_cost_approval(services):
    t = services.queue.create("job", "x")
    services.queue.transition(t.id, "awaiting_approval")
    with pytest.raises(InvalidTransition, match="Reject that approval"):
        services.queue.set_tier(t.id, "strong")
    services.queue.approve_cost(t.id)
    assert services.queue.get(t.id).cost_approved
    services.queue.set_tier(t.id, "strong")
    assert not services.queue.get(t.id).cost_approved


def test_tier_locked_after_start(services):
    services.queue.create("job", "x")
    services.queue.claim_next()
    with pytest.raises(InvalidTransition):
        services.queue.set_tier(1, "strong")


def test_role_tiers_from_config():
    raw = raw_config()
    raw["agents"] = {"student_projects": {"monthly_cap_usd": 30,
                                          "roles": {"planner": "standard", "builder": "strong"}}}
    router = ModelRouter(Settings.model_validate(raw))
    assert router.tier_for_role("student_projects", "builder") == "strong"
    assert router.tier_for_role("student_projects", "planner") == "standard"
    assert router.tier_for_role("student_projects", "reviewer") == "cheap"
    assert router.tier_for_role("student_projects", "reviewer", default="standard") == "standard"
    assert router.tier_for_role("general", "anything") == "cheap"


def test_config_rejects_bad_agent_settings():
    raw = raw_config()
    raw["agents"] = {"x": {"roles": {"builder": "turbo"}}}
    with pytest.raises(ValidationError, match="turbo"):
        Settings.model_validate(raw)
    raw["agents"] = {"x": {"monthly_cap_usd": 500}}
    with pytest.raises(ValidationError, match="above the overall cap"):
        Settings.model_validate(raw)


def test_agent_cap_blocks_only_that_agent(db, settings, clock):
    budget = BudgetGate(db, settings.budget, settings.tz, clock, agent_caps={"general": 10.0})
    spend(budget, 9.9, agent="general")
    assert not budget.check(worst_case_usd=0.2, agent="general").allowed
    assert "general" in budget.check(worst_case_usd=0.2, agent="general").reason
    assert budget.check(worst_case_usd=0.2, agent="boss").allowed
    assert budget.check(worst_case_usd=0.05, agent="general").allowed


async def test_agent_cap_enforced_on_tasks_and_shown_in_spend(settings, backend, notifier, clock):
    from jarvis.app import build_services
    data = settings.model_dump()
    data["agents"] = {"general": {"monthly_cap_usd": 5.0}}
    svc = build_services(Settings.model_validate(data), backend, notifier, now=clock)
    spend(svc.budget, 4.999, agent="general")   # no room left for even one cheap call
    svc.queue.create("job", "x")
    await svc.pool.run_once()
    assert svc.queue.get(1).status == "blocked_budget"
    assert "general" in notifier.texts[-1] and backend.calls == []
    assert "general $5.00/$5.00" in svc.boss.spend_text()
    svc.db.close()
