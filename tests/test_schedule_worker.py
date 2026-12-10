"""Routing to the schedule worker and its calendar tools (mocked model).
Clock: 2026-12-11 09:00 UTC = 18:00 KST."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from tests.fakes import text_response, tool_response, triage_json

KST = ZoneInfo("Asia/Seoul")


def kst(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=KST).astimezone(timezone.utc)


async def test_triage_routes_to_schedule_worker(services, backend, notifier):
    backend.triage.append(text_response(triage_json(agent="schedule", title="Add exam")))
    await services.boss.handle_message("add my exam on Dec 20 at 10")
    task = services.queue.get(1)
    assert task.owner_agent == "schedule" and task.tier == "cheap"
    assert "queued for schedule" in notifier.texts[-1]
    schema = backend.calls[0]["output_config"]["format"]["schema"]
    assert schema["properties"]["agent"]["enum"] == ["general", "schedule", "github", "research", "fiverr", "jobs",
                                                   "applications", "coach"]  # devteam is not routable
    assert "schedule:" in backend.calls[0]["system"]


async def test_unknown_agent_falls_back_to_general(services, backend):
    backend.triage.append(text_response(triage_json(agent="general")))
    await services.boss.handle_message("x")
    assert services.queue.get(1).owner_agent == "general"


async def test_schedule_worker_adds_event_with_reminder(services, backend, notifier):
    services.queue.create("Add exam", "Exam on 2026-12-20 10:00", owner_agent="schedule")
    backend.work.append(tool_response("add_event", {
        "title": "Exam", "start": "2026-12-20 10:00", "kind": "event", "category": "study"}))
    backend.work.append(text_response("Added your exam on Sun 20 Dec 10:00."))
    await services.pool.run_once()

    assert services.queue.get(1).status == "done"
    event = services.calendar.get(1)
    assert event.title == "Exam" and event.start == kst(2026, 12, 20, 10)
    reminders = services.scheduler.pending("reminder")
    assert [j.run_at_dt for j in reminders] == [kst(2026, 12, 20, 9, 30)]
    first_call = backend.calls[0]
    assert {"add_event", "move_event", "cancel_event", "add_reminder"} <= {t["name"] for t in first_call["tools"]}
    assert "Asia/Seoul" in first_call["system"] and "Friday 2026-12-11 18:00" in first_call["system"]
    tool_result = backend.calls[1]["messages"][-1]["content"][0]["content"]
    assert tool_result.startswith("Added #1 Sun 20 Dec 10:00–11:00 Exam")


async def test_conflict_is_reported_to_model(services, backend):
    services.schedule.add_event("Lab meeting", "2026-12-14 10:00", "2026-12-14 11:00")
    services.queue.create("Add call", "call", owner_agent="schedule")
    backend.work.append(tool_response("add_event", {
        "title": "Call", "start": "2026-12-14 10:30", "kind": "event", "category": "other"}))
    backend.work.append(text_response("Added, but it overlaps the lab meeting."))
    await services.pool.run_once()
    tool_result = backend.calls[1]["messages"][-1]["content"][0]["content"]
    assert "Conflicts with: #1" in tool_result and "Lab meeting" in tool_result


async def test_move_needs_approval_then_reschedules_reminder(services, backend, notifier):
    event, _ = services.schedule.add_event("Meeting", "2026-12-14 10:00")
    services.queue.create("Move meeting", "move it to 15:00", owner_agent="schedule")
    backend.work.append(tool_response("move_event", {"event_id": event.id, "new_start": "2026-12-14 15:00"}))
    backend.work.append(text_response("Waiting for your approval to move it."))
    await services.pool.run_once()

    assert services.calendar.get(event.id).start == kst(2026, 12, 14, 10)   # unchanged
    approval = services.approvals.pending()[0]
    assert approval.action == "calendar.move_event" and approval.risk == "sensitive"
    assert any(t.startswith("🔐 Approval") and "Move #1" in t for t in notifier.texts)

    outcome = await services.boss.decide(approval.id, True)
    assert "Moved: #1 Mon 14 Dec 15:00–16:00 Meeting" in outcome
    assert [j.run_at_dt for j in services.scheduler.pending("reminder")] == [kst(2026, 12, 14, 14, 30)]


async def test_cancel_needs_approval_and_reject_keeps_event(services, backend):
    event, _ = services.schedule.add_event("Dinner", "2026-12-15 19:00")
    services.queue.create("Cancel dinner", "cancel it", owner_agent="schedule")
    backend.work.append(tool_response("cancel_event", {"event_id": event.id}))
    backend.work.append(text_response("Waiting for approval."))
    await services.pool.run_once()
    approval = services.approvals.pending()[0]
    await services.boss.decide(approval.id, False)
    assert services.calendar.get(event.id).status == "active"
    assert len(services.scheduler.pending("reminder")) == 1

    await services.ctx.request_approval("calendar.cancel_event", {"event_id": event.id},
                                        summary="Cancel dinner", requested_by="test")
    second = services.approvals.pending()[0]
    assert "Cancelled" in await services.boss.decide(second.id, True)
    assert services.calendar.get(event.id).status == "cancelled"
    assert services.scheduler.pending("reminder") == []


async def test_reminder_tool_and_delivery(services, backend, notifier, clock):
    services.queue.create("Remind me", "stretch at 19:00", owner_agent="schedule")
    backend.work.append(tool_response("add_reminder", {"when": "19:00", "text": "Stretch"}))
    backend.work.append(text_response("Reminder set for 19:00."))
    await services.pool.run_once()
    job = services.scheduler.pending("reminder")[0]
    assert job.run_at_dt == kst(2026, 12, 11, 19, 0)
    clock.now = kst(2026, 12, 11, 19, 0)
    await services.scheduler.run_due()
    assert notifier.texts[-1] == "⏰ Stretch"


async def test_event_reminder_text(services, notifier, clock):
    services.schedule.add_event("Lab meeting", "2026-12-14 10:00", location="Room 301")
    clock.now = kst(2026, 12, 14, 9, 30)
    await services.scheduler.run_due()
    assert notifier.texts[-1] == "⏰ 10:00 Lab meeting @ Room 301 (in 30 min)"


def test_general_worker_cannot_request_calendar_actions(services):
    tools, _, _ = services.pool.workers["general"]._tools(services.ctx)
    request = next(t for t in tools if t["name"] == "request_approval")
    assert not any(a.startswith("calendar.") for a in request["input_schema"]["properties"]["action"]["enum"])
    assert "add_event" not in {t["name"] for t in tools}


def test_task_deadlines(services):
    services.queue.create("Paper draft", "x", deadline="2026-12-14")
    services.queue.create("Far away", "x", deadline="2027-02-01")
    services.queue.create("No deadline", "x")
    assert [t.title for t in services.schedule.task_deadlines(7)] == ["Paper draft"]
