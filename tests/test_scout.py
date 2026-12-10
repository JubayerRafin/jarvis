"""Research scout: approvals, new-paper filtering, ranking, quiet days, schedule.
Clock: Fri 2026-12-11 18:00 KST."""

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

from jarvis.app import build_services
from jarvis.boss.telegram_bot import TelegramNotifier, build_application
from tests.conftest import spend
from tests.fakes import FakeBackend, FakeNotifier, text_response

KST = ZoneInfo("Asia/Seoul")

ARXIV = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry><id>http://arxiv.org/abs/2612.01111v1</id><published>2026-12-09T00:00:00Z</published>
    <title>Layout-Aware Translation of Slide Decks</title><summary>Translating PPTX while keeping layout.</summary>
    <author><name>A. Kim</name></author></entry>
  <entry><id>http://arxiv.org/abs/2612.02222v1</id><published>2026-12-08T00:00:00Z</published>
    <title>A Benchmark for Recipe Generation</title><summary>Cooking.</summary>
    <author><name>B. Lee</name></author></entry>
  <entry><id>http://arxiv.org/abs/2611.03333v1</id><published>2026-11-01T00:00:00Z</published>
    <title>Older Document Translation Work</title><summary>Too old for this week.</summary>
    <author><name>C. Park</name></author></entry>
</feed>"""
S2 = {"data": [{"title": "Layout-aware translation of slide decks", "publicationDate": "2026-12-10",
                "year": 2026, "authors": [{"name": "A. Kim"}], "url": "https://s2/1", "venue": "", "abstract": "dup"},
               {"title": "Year Only Paper", "publicationDate": None, "year": 2026, "authors": [],
                "url": "https://s2/2", "venue": "", "abstract": ""}]}


def transport():
    def handle(request):
        if request.url.host == "export.arxiv.org":
            return httpx.Response(200, text=ARXIV)
        return httpx.Response(200, json=S2)
    return httpx.MockTransport(handle)


@pytest.fixture
def svc(settings, backend, notifier, clock):
    s = build_services(settings, backend, notifier, now=clock, papers_transport=transport())
    yield s
    s.db.close()


def enable(svc):
    svc.plugins.approve("scout", "read")
    svc.plugins.approve("papers", "read")


def rank(*items):
    return text_response(json.dumps({"items": [{"number": n, "why": w} for n, w in items]}))


async def test_off_until_approved(svc, backend):
    sc = svc.boss.scout
    assert "/plugin_approve scout read" in sc.add("document translation")
    assert "/plugin_approve scout read" in await sc.now()
    assert await svc.scout.run() is None and backend.calls == []
    svc.plugins.approve("scout", "read")
    assert "/plugin_approve papers read" in await sc.now()


async def test_new_papers_ranked_and_reported_once(svc, backend):
    enable(svc)
    svc.boss.scout.add("layout-preserving document translation")
    backend.triage.append(rank((1, "Same goal as TransformX for slides; compare on PPTX.")))
    message = await svc.boss.scout.now()
    assert message.startswith("🔭 Research scout · 1 new paper")
    assert "[2026-12-09] Layout-Aware Translation of Slide Decks — A. Kim" in message
    assert "→ Same goal as TransformX for slides" in message
    assert "Recipe" not in message and "Older Document" not in message and "Year Only" not in message
    prompt = backend.calls[0]["messages"][0]["content"]
    assert "Recipe" in prompt and "Older Document" not in prompt      # only this week's papers are ranked
    assert backend.calls[0]["model"] == "claude-haiku-5-5"
    assert svc.memory.search("scout")                                  # remembered for /search
    assert await svc.boss.scout.now() == "Nothing new since the last check."
    assert len(backend.calls) == 1                                     # no model call on a quiet day
    assert "2 papers checked" in svc.boss.scout.list()


async def test_without_model_lists_by_date(svc, backend):
    enable(svc)
    svc.settings.scout.use_model = False
    svc.boss.scout.add("translation")
    message = await svc.scout.run()
    assert "Layout-Aware" in message and "Recipe" in message and backend.calls == []


async def test_budget_block_still_reports(svc, backend):
    enable(svc)
    svc.boss.scout.add("translation")
    spend(svc.budget, 99.99)
    message = await svc.scout.run()
    assert "Layout-Aware" in message and "→" not in message and backend.calls == []


async def test_off_topic_results_stay_quiet(svc, backend):
    enable(svc)
    svc.boss.scout.add("translation")
    backend.triage.append(rank())
    assert await svc.scout.run() is None
    assert svc.scout.store.seen_count(1) == 2


async def test_topic_commands(svc):
    enable(svc)
    sc = svc.boss.scout
    assert sc.list().startswith("No watch topics")
    assert sc.add("ab").startswith("Usage")
    assert sc.add("graph neural networks") == "🔭 Watching #1: graph neural networks"
    assert sc.remove(1) == "Stopped watching #1." and sc.remove(1).endswith("is not being watched.")
    svc.settings.scout.max_topics = 1
    sc.add("one")
    assert "already watch 1" in sc.add("two")


async def test_daily_job(svc, backend, notifier, clock):
    enable(svc)
    svc.boss.scout.add("translation")
    svc.ensure_health_jobs()
    job = svc.scheduler.pending("scout")[0]
    assert job.run_at_dt == datetime(2026, 12, 12, 7, 30, tzinfo=KST).astimezone(timezone.utc)
    backend.triage.append(rank((1, "Relevant.")))
    clock.now = job.run_at_dt
    await svc.scheduler.run_due()
    assert notifier.texts[-1].startswith("🔭 Research scout")


def test_listed_as_plugin_and_commands_registered(svc):
    assert "scout [off]" in svc.boss.plugins_text()
    app = build_application("123456789:" + "A" * 35, 42, svc.boss, TelegramNotifier(42))
    commands = {c for g in app.handlers.values() for h in g for c in getattr(h, "commands", ())}
    assert {"scout_add", "scout", "scout_remove", "scout_now"} <= commands
