"""Docs writer and portfolio updater: approvals and the tasks they hand to the github worker."""

import pytest

from jarvis.boss.telegram_bot import TelegramNotifier, build_application


def test_need_their_own_approval_and_github_write(services):
    w = services.boss.writers
    with pytest.raises(ValueError, match="docs_writer read"):
        w.docs("jarvis")
    services.plugins.approve("docs_writer", "read")
    with pytest.raises(ValueError, match="github read"):
        w.docs("jarvis")
    services.plugins.approve("github", "read")
    with pytest.raises(ValueError, match="github write"):
        w.docs("jarvis")
    assert w.docs(" ").startswith("Usage")


def test_docs_task(services):
    for p, level in (("docs_writer", "read"), ("github", "read"), ("github", "write")):
        services.plugins.approve(p, level)
    out = services.boss.writers.docs("todo-cli setup and examples")
    assert out.startswith("📋 #1 queued for github: Docs for todo-cli") and "sonnet-5-5" in out
    task = services.queue.get(1)
    assert task.owner_agent == "github" and task.tier == "standard"
    assert "focusing on: setup and examples" in task.description
    assert "Document only what exists" in task.description and "gh_open_draft_pr" in task.description


def test_portfolio_task_lists_finished_projects(services):
    for p, level in (("portfolio", "read"), ("github", "read"), ("github", "write")):
        services.plugins.approve(p, level)
    project = services.devteam.store.create("Todo CLI", "JubayerRafin/todo-cli", "A CLI")
    services.devteam.store.update(project.id, status="done")
    services.boss.writers.portfolio("highlight JARVIS first")
    task = services.queue.get(1)
    assert "JubayerRafin/JubayerRafin" in task.description
    assert "Todo CLI (JubayerRafin/todo-cli)" in task.description
    assert "highlight JARVIS first" in task.description and "Never invent projects" in task.description


def test_registered(services):
    app = build_application("123456789:" + "A" * 35, 42, services.boss, TelegramNotifier(42))
    commands = {c for g in app.handlers.values() for h in g for c in getattr(h, "commands", ())}
    assert {"docs_write", "portfolio_update"} <= commands
    text = services.boss.plugins_text()
    assert "docs_writer [off]" in text and "portfolio [off]" in text
