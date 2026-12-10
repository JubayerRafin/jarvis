"""Morning briefing and direct schedule commands. Clock: Fri 2026-12-11 18:00 KST."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from jarvis.boss.telegram_bot import TelegramNotifier, build_application
from jarvis.schedule.timeparse import TimeParseError
from tests.conftest import spend
from tests.fakes import text_response

KST = ZoneInfo("Asia/Seoul")


def kst(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=KST).astimezone(timezone.utc)


@pytest.fixture
def morning(services, clock):
    """Sat 12 Dec, 07:00 KST, with a few things scheduled."""
    s = services.schedule
    s.add_event("Lab meeting", "2026-12-12 10:00", "2026-12-12 11:00", category="study", location="Room 301")
    s.add_event("Call", "2026-12-12 10:30", category="internship")
    s.add_event("Paper draft due", "2026-12-14", kind="deadline", category="paper")
    services.queue.create("Fiverr gig copy", "x", deadline="2026-12-12")
    services.queue.create("Ask me", "x", status="needs_input", question="Which venue?")
    spend(services.budget, 3.2)
    clock.now = kst(2026, 12, 12, 7, 0)
    return services


def test_briefing_text(morning):
    text = morning.briefing.text()
    assert text.splitlines()[0] == "☀️ Sat 12 Dec"
    assert "• Sat 12 Dec 10:00–11:00 Lab meeting [study] @ Room 301" in text
    assert "⚠️ Overlap: #1 Lab meeting and #2 Call" in text
    assert "• Mon 14 Dec ⏳ Paper draft due [paper] · in 2 days" in text
    assert "• task #1 Fiverr gig copy · due Sat 12 Dec · today" in text
    assert "Waiting on you: ❓ #2" in text
    assert "Open tasks: 2 · Spend: $3.20 of $100.00 this month" in text


def test_empty_day(services):
    assert "• Nothing scheduled." in services.briefing.text()


async def test_briefing_with_model_plan(morning, backend):
    backend.work.append(text_response("1. Prep for lab meeting before 10:00.\n2. Finish gig copy."))
    text = await morning.briefing.compose(use_model=True)
    assert text.endswith("Suggested plan:\n1. Prep for lab meeting before 10:00.\n2. Finish gig copy.")
    call = backend.calls[0]
    assert call["model"] == "claude-haiku-5-5" and "tools" not in call
    assert {r["name"] for r in morning.budget.breakdown()["by_agent"]} >= {"schedule"}


async def test_briefing_skips_plan_when_budget_blocked(morning, backend):
    spend(morning.budget, 96.8)              # inside the essential reserve
    text = await morning.briefing.compose(use_model=True)
    assert "Suggested plan" not in text and backend.calls == []


async def test_daily_briefing_job_sends_at_eight(services, notifier, clock):
    services.settings.schedule.briefing_uses_model = False
    job = services.ensure_briefing()
    assert job.run_at_dt == kst(2026, 12, 12, 8, 0)
    assert services.ensure_briefing().id == job.id
    clock.now = kst(2026, 12, 12, 8, 0)
    await services.scheduler.run_due()
    assert notifier.texts[-1].startswith("☀️ Sat 12 Dec")
    assert services.scheduler.get(job.id).run_at_dt == kst(2026, 12, 13, 8, 0)


async def test_briefing_command(services, backend):
    cmds = services.boss.schedule
    services.ensure_briefing()
    assert "Next briefing: Sat 12 Dec 08:00" in await cmds.briefing_setting("")
    assert "set for 07:30" in await cmds.briefing_setting("07:30")
    assert [j.run_at_dt for j in services.scheduler.pending("briefing")] == [kst(2026, 12, 12, 7, 30)]
    assert "turned off" in await cmds.briefing_setting("off")
    assert services.scheduler.pending("briefing") == []
    assert "is off" in await cmds.briefing_setting("")
    services.settings.schedule.briefing_uses_model = False
    assert (await cmds.briefing_setting("now")).startswith("☀️")
    with pytest.raises(TimeParseError):
        await cmds.briefing_setting("7pm")


def test_event_and_deadline_commands(services):
    cmds = services.boss.schedule
    out = cmds.add_event(["2026-12-14", "10:00", "study", "Lab", "meeting"])
    assert out == "📅 Added #1 Mon 14 Dec 10:00–11:00 Lab meeting [study]"
    clash = cmds.add_event(["2026-12-14", "10:30", "Call"])
    assert "⚠️ Overlaps: #1" in clash
    deadline = cmds.add_event(["2026-12-20", "paper", "Submit", "draft"], "deadline")
    assert deadline == "📅 Added #3 Sun 20 Dec ⏳ Submit draft [paper]"
    assert "Usage" in cmds.add_event(["2026-12-20"])
    agenda = cmds.agenda("10")
    assert agenda.startswith("📅 Next 10 days:") and agenda.count("\n") == 3


def test_reminder_commands(services):
    cmds = services.boss.schedule
    assert cmds.remind(["19:30", "call", "home"]) == "⏰ Reminder #1 set for Fri 11 Dec 19:30."
    assert "Sat 12 Dec 07:00" in cmds.remind(["2026-12-12", "07:00", "gym"])
    assert "Mon 14 Dec 09:00" in cmds.remind(["2026-12-14", "pay", "rent"])
    listing = cmds.reminders()
    assert listing.splitlines()[0] == "#1 Fri 11 Dec 19:30 call home"
    assert cmds.unremind(1) == "Reminder #1 cancelled."
    assert cmds.unremind(1) == "Reminder #1 is not pending."
    assert cmds.unremind(99) == "Reminder #99 not found."
    with pytest.raises(ValueError, match="passed"):
        cmds.remind(["2026-12-10", "09:00", "too", "late"])
    with pytest.raises(ValueError):
        cmds.remind([])


async def test_move_and_cancel_commands_need_approval(services, notifier):
    cmds = services.boss.schedule
    cmds.add_event(["2026-12-14", "10:00", "Meeting"])
    assert await cmds.move_event(["1", "2026-12-14", "15:00"]) == "Waiting for your approval."
    assert services.calendar.get(1).start == kst(2026, 12, 14, 10)
    assert "Move #1" in notifier.last["text"]
    assert await cmds.cancel_event(1) == "Waiting for your approval."
    move, cancel = services.approvals.pending()
    assert "Moved" in await services.boss.decide(move.id, True)
    assert services.calendar.get(1).start == kst(2026, 12, 14, 15)
    assert "Cancelled" in await services.boss.decide(cancel.id, True)
    assert "Usage" in await cmds.move_event([])


def test_schedule_commands_registered_in_telegram(services):
    app = build_application("123456789:" + "A" * 35, 42, services.boss, TelegramNotifier(42))
    commands = {c for g in app.handlers.values() for h in g for c in getattr(h, "commands", ())}
    assert {"today", "agenda", "event", "deadline", "remind", "reminders", "unremind",
            "briefing", "move_event", "cancel_event", "tier"} <= commands
