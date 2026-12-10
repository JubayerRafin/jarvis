"""End-to-end smoke tests with a mocked model and a mocked Telegram.
No API key, bot token or network is used."""

import pytest

from jarvis.app import build_services
from jarvis.boss.telegram_bot import TelegramNotifier, build_application, build_setup_application
from tests.conftest import spend
from tests.fakes import text_response, tool_response, triage_json


async def test_message_to_task_to_priced_report(services, backend, notifier):
    backend.triage.append(text_response(triage_json(title="Summarise notes")))
    backend.work.append(text_response("Here is the summary.", input_tokens=2_000, output_tokens=400))

    await services.boss.handle_message("Summarise my TransformX notes")
    assert "#1 queued" in notifier.texts[-1] and "haiku-5-5" in notifier.texts[-1]

    assert await services.pool.run_once()
    task = services.queue.get(1)
    assert task.status == "done" and task.result == "Here is the summary."
    assert task.models_used == "claude-haiku-5-5"
    assert (task.input_tokens, task.output_tokens) == (2_000, 400)
    assert task.cost_usd == pytest.approx((2_000 * 0.10 + 400 * 0.50) / 1e6)
    report = notifier.texts[-1]
    assert report.startswith("✅ #1 Summarise notes") and "$0.0004" in report
    assert services.memory.search("summarise")  # result remembered
    # Boss triage was priced and attributed to the boss.
    assert {r["name"] for r in services.budget.breakdown()["by_agent"]} == {"boss", "general"}


async def test_state_survives_restart(settings, backend, notifier, clock):
    first = build_services(settings, backend, notifier, now=clock)
    backend.triage.append(text_response(triage_json()))
    await first.boss.handle_message("do something")
    first.queue.claim_next()            # simulate a crash mid-task
    spent = first.budget.spent()
    first.db.close()

    second = build_services(settings, backend, notifier, now=clock)
    assert second.queue.get(1).status == "running"
    assert second.queue.recover_interrupted() == [1]
    assert second.budget.spent() == spent > 0
    second.db.close()


async def test_direct_answer_creates_no_task(services, backend, notifier):
    backend.triage.append(text_response(triage_json(action="answer", reply="Hi Jubayer.")))
    await services.boss.handle_message("hello")
    assert notifier.texts == ["Hi Jubayer."]
    assert services.queue.list() == []


async def test_clarifying_question_and_reply(services, backend, notifier):
    backend.triage.append(text_response(triage_json(
        action="clarify", reply="Which paper venue?", title="Draft abstract")))
    await services.boss.handle_message("Draft the abstract")
    question = notifier.last
    assert question["text"].startswith("❓ #1 Which paper venue?")
    assert services.queue.get(1).status == "needs_input"

    await services.boss.handle_message("ACL 2027", reply_to_message_id=question["id"])
    task = services.queue.get(1)
    assert task.status == "queued" and "A: ACL 2027" in task.description
    assert len(backend.calls) == 1      # the reply did not cost a model call


async def test_worker_can_ask_the_owner(services, backend, notifier):
    services.queue.create("Book plan", "Plan the week")
    backend.work.append(tool_response("ask_user", {"question": "Which week?"}))
    await services.pool.run_once()
    assert services.queue.get(1).status == "needs_input"
    assert notifier.texts[-1].startswith("❓ #1 Which week?")


async def test_tool_loop_uses_memory(services, backend):
    services.memory.add("decision", "Venue", "Target venue is EMNLP.")
    services.queue.create("Pick venue", "Which venue did I choose?")
    backend.work.append(tool_response("memory_search", {"query": "venue"}))
    backend.work.append(text_response("You chose EMNLP."))
    await services.pool.run_once()
    assert services.queue.get(1).result == "You chose EMNLP."
    tool_result = backend.calls[1]["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and "EMNLP" in tool_result["content"]


async def test_expensive_task_waits_for_approval(services, backend, notifier):
    services.settings.budget.ask_above_usd = 0.01
    backend.triage.append(text_response(triage_json(kind="paper", title="Novelty check")))
    await services.boss.handle_message("Check novelty of my redaction idea")
    assert "opus-5-5" in notifier.texts[-1]

    await services.pool.run_once()
    task = services.queue.get(1)
    assert task.status == "awaiting_approval"
    ask = notifier.last
    assert ask["text"].startswith("🔐 Approval #1") and ask["buttons"][0][1] == "appr:1:yes"
    assert len(backend.calls) == 1      # only triage; the task did not run

    assert "approved and queued" in await services.boss.decide(1, True)
    backend.work.append(text_response("Novelty report.", model="claude-opus-5-5"))
    await services.pool.run_once()
    assert services.queue.get(1).status == "done"
    assert backend.calls[-1]["model"] == "claude-opus-5-5"


async def test_rejecting_expensive_task_cancels_it(services, backend):
    services.settings.budget.ask_above_usd = 0.0
    services.queue.create("Big job", "x", tier="strong")
    await services.pool.run_once()
    assert "cancelled" in await services.boss.decide(1, False)
    assert services.queue.get(1).status == "cancelled" and backend.calls == []


async def test_irreversible_action_needs_approval(services, notifier):
    note = services.memory.add("fact", "Old idea", "drop this")
    assert await services.boss.forget(note.id) == "Waiting for your approval."
    assert services.memory.get(note.id) is not None          # still there
    assert "Permanently delete note" in notifier.last["text"]
    approval_id = int(notifier.last["buttons"][0][1].split(":")[1])
    assert "deleted" in await services.boss.decide(approval_id, True)
    assert services.memory.get(note.id) is None


async def test_worker_requested_delete_is_gated(services, backend, notifier):
    note = services.memory.add("fact", "Scratch", "temporary")
    services.queue.create("Clean memory", "Delete the scratch note")
    backend.work.append(tool_response("request_approval", {
        "action": "memory.delete_note", "payload": {"note_id": note.id}, "summary": "Delete scratch note"}))
    backend.work.append(text_response("Requested approval to delete the note."))
    await services.pool.run_once()
    assert services.memory.get(note.id) is not None
    assert any(t.startswith("🔐 Approval") for t in notifier.texts)
    assert services.approvals.pending()[0].action == "memory.delete_note"


async def test_budget_cap_blocks_work_without_api_call(services, backend, notifier):
    spend(services.budget, 100.0)
    await services.boss.handle_message("write me a poem")
    assert notifier.texts[0].startswith("⛔")
    assert backend.calls == []
    services.queue.create("queued earlier", "x")
    await services.pool.run_once()
    assert services.queue.get(1).status == "blocked_budget"
    assert backend.calls == []


async def test_budget_alert_sent_after_task(services, backend, notifier):
    spend(services.budget, 69.999)
    services.queue.create("tip over", "x")
    backend.work.append(text_response("done", model="claude-haiku-5-5", input_tokens=10_000, output_tokens=10_000))
    await services.pool.run_once()
    assert any(t.startswith("⚠️ Budget 70% used") for t in notifier.texts)


async def test_failed_model_call_is_reported(services, backend, notifier):
    services.queue.create("boom", "x")
    def explode(_):
        raise RuntimeError("API unavailable")
    backend.work.append(explode)
    await services.pool.run_once()
    task = services.queue.get(1)
    assert task.status == "failed" and "API unavailable" in task.error
    assert notifier.texts[-1].startswith("❌ #1")


async def test_commands_render(services):
    services.queue.create("a task", "x")
    assert "#1 [queued] a task" in services.boss.tasks_text()
    assert "Status: queued" in services.boss.status_text(1)
    assert services.boss.spend_text().startswith("💰")
    assert "clock [off]" in services.boss.plugins_text()
    assert "read access approved" in services.boss.plugin_approve("clock", "read")
    assert services.boss.add_note("decision Use SQLite first").startswith("📝 Saved decision")


def test_telegram_application_builds_without_network(services):
    token = "123456789:" + "A" * 35
    notifier = TelegramNotifier(42)
    app = build_application(token, 42, services.boss, notifier)
    handlers = [h for group in app.handlers.values() for h in group]
    commands = {c for h in handlers for c in getattr(h, "commands", ())}
    assert {"tasks", "status", "spend", "approve", "reject", "forget", "plugin_approve"} <= commands
    assert len(handlers) >= len(commands) + 2   # plus text and button handlers
    setup = build_setup_application(token)
    assert sum(len(g) for g in setup.handlers.values()) == 1
