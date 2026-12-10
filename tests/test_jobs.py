"""Job and internship tracker: pipeline, deadline reminders, worker, job watch.
Clock: Fri 2026-12-11 18:00 KST."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from jarvis.boss.telegram_bot import TelegramNotifier, build_application
from tests.fakes import text_response, tool_response

KST = ZoneInfo("Asia/Seoul")


def kst(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=KST).astimezone(timezone.utc)


def on(svc):
    svc.plugins.approve("jobs", "read")
    return svc.jobs


def reminders(svc):
    return sorted(j.run_at_dt for j in svc.scheduler.pending("reminder"))


def test_off_until_approved(services):
    with pytest.raises(ValueError, match="plugin_approve jobs read"):
        services.boss.jobs.list()


def test_deadline_goes_to_calendar_with_reminders(services):
    jt = on(services)
    job, new = jt.save("Naver", "ML Intern", url="https://careers.example/naver/123", deadline="2026-12-20",
                       location="Seongnam", fit_score=4, fit_reason="Python and NLP match")
    assert new and job.event_id
    event = services.calendar.get(job.event_id)
    assert event.kind == "deadline" and event.category == "internship" and event.title == "Apply: ML Intern at Naver"
    assert reminders(services) == [kst(2026, 12, 17, 9), kst(2026, 12, 19, 9)]
    assert "Application deadline in 3 days: ML Intern at Naver (#1)" in services.scheduler.pending("reminder")[0].payload["text"]

    jt.set_status(job.id, "applied", "via website")
    assert reminders(services) == []                                # no reminders after applying
    assert services.calendar.get(job.event_id).status == "active"   # the deadline itself stays
    assert "applied: via website" in services.jobs.store.get(job.id).notes
    jt.set_status(job.id, "interested")
    assert len(reminders(services)) == 2


def test_duplicates_and_past_deadlines(services):
    jt = on(services)
    a, _ = jt.save("Kakao", "Backend Intern", url="https://x.example/kakao?ref=tg")
    b, new = jt.save("Kakao", "Backend Intern", url="https://x.example/kakao/", deadline="2026-12-01")
    assert not new and a.id == b.id and b.deadline == "2026-12-01"
    assert reminders(services) == []                                # deadline already passed
    _, new = jt.save("Line", "Data Intern")
    assert new and len(jt.store.list()) == 2


def test_pipeline_and_follow_up(services, clock):
    jt = on(services)
    jt.save("Naver", "ML Intern", deadline="2026-12-20", fit_score=4)
    applied, _ = jt.save("Samsung", "SW Intern")
    jt.set_status(applied.id, "applied")
    closed, _ = jt.save("Coupang", "Intern")
    jt.set_status(closed.id, "rejected")
    text = services.boss.jobs.list()
    assert "Interested:\n  ⭐ #1 ML Intern — Naver · due 2026-12-20 (9d) · fit 4/5" in text
    assert "Applied:\n  📨 #2 SW Intern — Samsung" in text and "Closed: 1" in text
    assert "Follow up" not in text
    clock.advance(days=15)
    assert "Follow up (applied, no update for 14+ days): #2 Samsung" in services.boss.jobs.list()


async def test_worker_tracks_pasted_posting(services, backend):
    jt = on(services)
    jt.set_profile("CS student, Python, NLP, based in Seoul, available June-August 2027.")
    out = services.boss.jobs.add("Naver ML internship, Seongnam. Apply by 2026-12-20. Python, NLP.")
    assert out.startswith("📋 #1 queued for jobs") and services.queue.get(1).owner_agent == "jobs"
    backend.work += [
        tool_response("career_profile", {}),
        tool_response("job_save", {"company": "Naver", "role": "ML Intern", "url": "", "location": "Seongnam",
                                   "kind": "internship", "deadline": "2026-12-20", "fit": 4,
                                   "fit_reason": "Strong: Python, NLP. Gap: no production ML yet."}),
        text_response("Tracking Naver ML Intern, fit 4/5. Reminders on 17 and 19 Dec."),
    ]
    await services.pool.run_once()
    job = jt.store.get(1)
    assert job.company == "Naver" and job.fit_score == 4 and job.source == "task #1"
    convo = backend.calls[-1]["messages"]
    assert "CS student" in convo[2]["content"][0]["content"]
    assert "Deadline reminders set" in convo[4]["content"][0]["content"]
    assert "never apply" in backend.calls[0]["system"]


async def test_worker_tools_refuse_when_off(services, backend):
    services.queue.create("Track", "x", owner_agent="jobs")
    backend.work += [tool_response("job_save", {"company": "A", "role": "B", "url": "", "location": "",
                                                "kind": "job", "deadline": "", "fit": 3, "fit_reason": ""}),
                     text_response("The tracker is off.")]
    await services.pool.run_once()
    result = backend.calls[-1]["messages"][2]["content"][0]
    assert result["is_error"] and "/plugin_approve jobs read" in result["content"]
    assert services.jobs.store.list() == []


def postings(*items):
    return tool_response("report_postings", {"postings": [
        {"company": c, "role": r, "url": u, "location": "Seoul", "kind": "internship", "deadline": d,
         "fit": f, "reason": why} for c, r, u, d, f, why in items]})


async def test_job_watch(services, backend):
    jt = on(services)
    jc = services.boss.jobs
    assert "/plugin_approve web read" in await jc.watch_now()
    services.plugins.approve("web", "read")
    assert "/career_profile" in await jc.watch_now()
    jt.set_profile("CS student, Python, NLP.")
    assert "/job_watch_add" in await jc.watch_now()
    jc.watch_add("summer 2027 ML internship Seoul")
    jt.save("Kakao", "NLP Intern", url="https://jobs.example/kakao-nlp")
    results = postings(
        ("Naver", "ML Intern", "https://jobs.example/naver-ml", "2026-12-20", 4, "Python and NLP"),
        ("Toss", "iOS Intern", "https://jobs.example/toss-ios", "", 2, "Swift-heavy"),
        ("Kakao", "NLP Intern", "https://jobs.example/kakao-nlp", "", 5, "Already tracked"))
    backend.work.append(results)
    message = await jc.watch_now()
    assert message.startswith("💼 Job watch · 1 new suggestion")
    assert "💡 #2 ML Intern — Naver" in message and "Toss" not in message and "→ Python and NLP" in message
    naver = jt.store.get(2)
    assert naver.status == "suggested" and reminders(services) == []   # no reminders until you pick it
    call = backend.calls[0]
    web = next(t for t in call["tools"] if t.get("name") == "web_search")
    assert web["max_uses"] == 3 and call["model"] == "claude-haiku-5-5"
    assert "Never invent a posting" in call["system"]
    backend.work.append(results)
    assert await jc.watch_now() == "No new postings that fit."
    assert jc.status(2, "interested").endswith("Deadline reminders are on.")
    assert len(reminders(services)) == 2


async def test_watch_runs_only_on_watch_days(services, backend, notifier, clock):
    jt = on(services)
    services.plugins.approve("web", "read")
    jt.set_profile("CS student")
    services.boss.jobs.watch_add("ML internship")
    services.ensure_health_jobs()
    job = services.scheduler.pending("jobwatch")[0]
    assert job.run_at_dt == kst(2026, 12, 12, 9, 30)
    for day in (12, 13):                                   # Saturday, Sunday: no run
        clock.now = kst(2026, 12, day, 9, 30)
        await services.scheduler.run_due()
    assert backend.calls == []
    backend.work.append(postings(("Naver", "ML Intern", "https://jobs.example/n", "", 4, "fit")))
    clock.now = kst(2026, 12, 14, 9, 30)                    # Monday
    await services.scheduler.run_due()
    assert notifier.texts[-1].startswith("💼 Job watch")


def test_web_tools_reach_jobs_worker_only(services):
    services.plugins.approve("web", "read")
    for worker, expected in (("jobs", True), ("general", False), ("fiverr", False)):
        tools, _, _ = services.pool.workers[worker]._tools(services.ctx)
        assert ("web_search" in {t["name"] for t in tools}) is expected


def test_commands_registered(services):
    app = build_application("123456789:" + "A" * 35, 42, services.boss, TelegramNotifier(42))
    commands = {c for g in app.handlers.values() for h in g for c in getattr(h, "commands", ())}
    assert {"jobs", "job", "job_add", "job_status", "career_profile", "job_watch_add", "job_watch",
            "job_watch_remove", "job_watch_now"} <= commands
    assert "jobs [off]" in services.boss.plugins_text()
