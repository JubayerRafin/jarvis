"""Scheduler, local calendar and time parsing (Korea time, UTC+9)."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from jarvis.core.scheduler import Scheduler
from jarvis.schedule.calendar import CalendarError, LocalCalendar
from jarvis.schedule.google import CalendarNotConnected, GoogleCalendarProvider
from jarvis.schedule.timeparse import TimeParseError, fmt_local, parse_hhmm, parse_local

KST = ZoneInfo("Asia/Seoul")
UTC = timezone.utc


def kst(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=KST).astimezone(UTC)


# ---- time parsing (clock fixture: 2026-12-11 09:00 UTC = 18:00 KST) -------
def test_parse_exact_and_all_day(clock):
    assert parse_local("2026-12-20 10:00", KST, clock()) == (datetime(2026, 12, 20, 1, 0, tzinfo=UTC), False)
    assert parse_local("2026-12-20", KST, clock()) == (datetime(2026, 12, 19, 15, 0, tzinfo=UTC), True)


def test_parse_clock_time_picks_next_occurrence(clock):
    later_today, _ = parse_local("19:30", KST, clock())
    assert later_today == kst(2026, 12, 11, 19, 30)
    tomorrow, _ = parse_local("07:00", KST, clock())
    assert tomorrow == kst(2026, 12, 12, 7, 0)


@pytest.mark.parametrize("bad", ["tomorrow", "25:00", "2026-13-01", "2026-12-20 9", ""])
def test_parse_rejects_bad_input(clock, bad):
    with pytest.raises(TimeParseError):
        parse_local(bad, KST, clock())


def test_hhmm_and_format():
    assert parse_hhmm("7:05") == (7, 5)
    with pytest.raises(TimeParseError):
        parse_hhmm("7.05")
    assert fmt_local(kst(2026, 12, 20, 10, 0), KST) == "Sun 20 Dec 10:00"
    assert fmt_local(kst(2026, 12, 20), KST, all_day=True) == "Sun 20 Dec"


# ---- calendar ---------------------------------------------------------------
@pytest.fixture
def cal(db, clock):
    return LocalCalendar(db, KST, clock)


def test_add_event_defaults_to_one_hour(cal):
    e = cal.add("Lab meeting", kst(2026, 12, 14, 10), category="study")
    assert e.end - e.start == timedelta(hours=1) and e.status == "active"


def test_between_and_day(cal):
    cal.add("Mon meeting", kst(2026, 12, 14, 10))
    cal.add("Paper deadline", kst(2026, 12, 16), kind="deadline", all_day=True, category="paper")
    cal.add("Next month", kst(2027, 1, 5, 10))
    week = cal.between(kst(2026, 12, 14), kst(2026, 12, 21))
    assert [e.title for e in week] == ["Mon meeting", "Paper deadline"]
    assert [e.title for e in cal.day(datetime(2026, 12, 16).date())] == ["Paper deadline"]


def test_conflicts_ignore_deadlines_and_adjacent_events(cal):
    cal.add("A", kst(2026, 12, 14, 10), end=kst(2026, 12, 14, 11))
    cal.add("Deadline", kst(2026, 12, 14, 10, 30), kind="deadline")
    cal.add("Right after", kst(2026, 12, 14, 11), end=kst(2026, 12, 14, 12))
    overlapping = cal.conflicts(kst(2026, 12, 14, 10, 30), kst(2026, 12, 14, 10, 45))
    assert [e.title for e in overlapping] == ["A"]
    assert cal.conflicts(kst(2026, 12, 14, 12), kst(2026, 12, 14, 13)) == []
    cal.add("B", kst(2026, 12, 14, 10, 30), end=kst(2026, 12, 14, 11, 30))
    pairs = cal.conflict_pairs(kst(2026, 12, 14), kst(2026, 12, 15))
    assert {(x.title, y.title) for x, y in pairs} == {("A", "B"), ("B", "Right after")}


def test_move_keeps_duration_and_cancel_keeps_row(cal):
    e = cal.add("Call", kst(2026, 12, 14, 10), end=kst(2026, 12, 14, 10, 30))
    moved = cal.move(e.id, kst(2026, 12, 15, 9))
    assert moved.start == kst(2026, 12, 15, 9) and moved.end == kst(2026, 12, 15, 9, 30)
    assert cal.cancel(e.id).status == "cancelled"
    assert cal.between(kst(2026, 12, 15), kst(2026, 12, 16)) == []
    with pytest.raises(CalendarError):
        cal.move(e.id, kst(2026, 12, 16, 9))


def test_bad_events_rejected(cal):
    with pytest.raises(CalendarError):
        cal.add("", kst(2026, 12, 14, 10))
    with pytest.raises(CalendarError):
        cal.add("Backwards", kst(2026, 12, 14, 10), end=kst(2026, 12, 14, 9))


def test_google_is_not_connected():
    with pytest.raises(CalendarNotConnected):
        GoogleCalendarProvider()


# ---- scheduler --------------------------------------------------------------
@pytest.fixture
def sched(db, clock):
    return Scheduler(db, KST, clock, catchup_hours=6)


async def test_one_off_job_runs_once(sched, clock):
    seen = []

    async def handler(job, late):
        seen.append((job.payload["text"], late))
    sched.register("reminder", handler)
    sched.add("reminder", clock() + timedelta(minutes=10), {"text": "stretch"})
    assert await sched.run_due() == 0
    clock.advance(minutes=10)
    assert await sched.run_due() == 1
    assert await sched.run_due() == 0
    assert seen == [("stretch", timedelta(0))]


async def test_late_one_off_job_still_runs(sched, clock):
    seen = []

    async def handler(job, late):
        seen.append(late)
    sched.register("reminder", handler)
    sched.add("reminder", clock() + timedelta(minutes=5), {"text": "x"})
    clock.advance(hours=20)                     # bot was down
    await sched.run_due()
    assert seen == [timedelta(hours=20) - timedelta(minutes=5)]


async def test_daily_job_repeats_at_local_time(sched, clock):
    runs = []

    async def handler(job, late):
        runs.append(clock().astimezone(KST).strftime("%m-%d %H:%M"))
    sched.register("briefing", handler)
    job = sched.ensure_daily("briefing", 8, 0)
    assert job.run_at_dt == kst(2026, 12, 12, 8, 0)           # tomorrow 08:00 KST
    assert sched.ensure_daily("briefing", 9, 0).id == job.id  # not duplicated
    clock.now = kst(2026, 12, 12, 8, 0)
    await sched.run_due()
    clock.now = kst(2026, 12, 13, 8, 1)
    await sched.run_due()
    assert runs == ["12-12 08:00", "12-13 08:01"]
    assert sched.get(job.id).run_at_dt == kst(2026, 12, 14, 8, 0)


async def test_daily_job_skipped_after_long_downtime(sched, clock):
    runs = []

    async def handler(job, late):
        runs.append(1)
    sched.register("briefing", handler)
    job = sched.ensure_daily("briefing", 8, 0)
    clock.now = kst(2026, 12, 12, 15, 0)                      # 7 hours late
    await sched.run_due()
    assert runs == [] and sched.get(job.id).run_at_dt == kst(2026, 12, 13, 8, 0)


async def test_failed_job_is_recorded(sched, clock):
    async def boom(job, late):
        raise RuntimeError("telegram down")
    sched.register("reminder", boom)
    job = sched.add("reminder", clock(), {"text": "x"})
    await sched.run_due()
    stored = sched.get(job.id)
    assert stored.status == "failed" and "telegram down" in stored.last_error


def test_set_daily_replaces_and_cancel(sched):
    first = sched.ensure_daily("briefing", 8, 0)
    second = sched.set_daily("briefing", 7, 30)
    assert sched.get(first.id).status == "cancelled"
    assert [j.id for j in sched.pending("briefing")] == [second.id]
    assert sched.cancel(second.id) and not sched.cancel(second.id)
