#!/usr/bin/env python3
"""Preview the dashboard locally with sample data. No API keys, no Telegram.

    python scripts/dashboard_demo.py      then open http://127.0.0.1:8711

Uses a throwaway database in a temporary folder and a fake model, so nothing
real is touched. The /demo-login address signs the browser in directly; it
exists only in this demo, never in the real server.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp import web  # noqa: E402

from jarvis.app import build_services  # noqa: E402
from jarvis.config import load_settings  # noqa: E402
from jarvis.core.kv import KV  # noqa: E402
from jarvis.core.router import TokenUsage  # noqa: E402
from jarvis.timeutil import iso, utcnow  # noqa: E402
from jarvis.web.auth import WebAuth  # noqa: E402
from jarvis.web.server import COOKIE, create_app  # noqa: E402

PORT = 8711


class NoModel:
    async def create(self, **kwargs):
        raise RuntimeError("The demo has no model.")


class Quiet:
    async def send(self, text, *, buttons=None):
        return None


def seed(s) -> None:
    now = utcnow()
    for days_ago, agent, model, cost in [(9, "research", "claude-sonnet-5-5", 0.21), (7, "devteam", "claude-opus-5-5", 0.92),
                                         (6, "general", "claude-haiku-5-5", 0.02), (4, "devteam", "claude-opus-5-5", 1.40),
                                         (3, "fiverr", "claude-sonnet-5-5", 0.05), (2, "research", "claude-sonnet-5-5", 0.18),
                                         (1, "boss", "claude-haiku-5-5", 0.03), (0, "devteam", "claude-opus-5-5", 0.74)]:
        s.db.execute("INSERT INTO llm_calls (agent, purpose, requested_model, model, input_tokens, output_tokens,"
                     " cost_usd, month, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (agent, "task", model, model, 20000, 3000, cost, s.budget.month_key(),
                      iso(now - timedelta(days=days_ago))))
    t = s.queue.create("Novelty check: layout-preserving PPTX translation",
                       "Check whether layout-preserving translation of PowerPoint slides with PII redaction is new. "
                       "Search recent papers first, list the closest prior work with links, and suggest buildable "
                       "contributions for the TransformX paper.", owner_agent="research", tier="standard")
    s.queue.claim_next()
    s.queue.create("Draft reply to buyer Sam", "Sam wants a Python scraper with CSV export and retries. Draft a "
                   "friendly reply with a price and delivery time.", owner_agent="fiverr", tier="standard")
    q = s.queue.create("Plan the week", "Plan next week around the exam, the paper deadline and two internship "
                       "applications.", owner_agent="schedule", status="needs_input", question="Which day is your exam?")
    s.budget.record_call(agent="research", purpose="task", requested_model="claude-sonnet-5-5", model="claude-sonnet-5-5",
                         usage=TokenUsage(30000, 4000), cost_usd=0.1, task_id=t.id)
    s.memory.add("decision", "Paper venue", "Target EMNLP 2027 for TransformX.")
    s.schedule.add_event("Lab meeting", (now.astimezone(s.settings.tz) + timedelta(hours=1)).strftime("%Y-%m-%d %H:00"),
                         category="study", location="Room 301")
    s.schedule.add_event("TransformX paper draft due", (now + timedelta(days=3)).astimezone(s.settings.tz).strftime("%Y-%m-%d"),
                         kind="deadline", category="paper")
    s.ensure_briefing()
    s.ensure_health_jobs()
    for name in ("papers", "scout", "jobs", "applications", "github"):
        s.plugins.approve(name, "read")
    s.jobs.save("Naver", "NLP Intern", deadline=(now + timedelta(days=9)).strftime("%Y-%m-%d"), fit_score=4,
                fit_reason="Strong NLP projects; no production ML yet.", location="Seongnam")
    s.jobs.save("Kakao", "Backend Intern", status="applied", fit_score=3, location="Pangyo")
    s.drafts.add("reply", "Scraper offer", "Hi Sam, thanks for the clear brief. I can deliver the scraper in 3 days...",
                 recipient="Sam")
    project = s.devteam.store.create("Todo CLI", "JubayerRafin/todo-cli", "A CLI todo app")
    s.devteam.store.set_plan(project.id, "CLI todo app with SQLite.", [
        {"title": "Core storage and CLI", "description": "x", "role": "developer"},
        {"title": "Search and tags", "description": "x", "role": "developer"},
        {"title": "README and usage", "description": "x", "role": "docs"}])
    s.devteam.store.update(project.id, status="active")
    m1, m2, _ = s.devteam.store.milestones(project.id)
    s.devteam.store.update_milestone(m1.id, status="pr_open", pr_number=7, pr_url="https://github.com/JubayerRafin/todo-cli/pull/7")
    s.devteam.store.update_milestone(m2.id, status="in_progress")
    s.backups.kv.set("health.last_backup", {"at": iso(now - timedelta(hours=7)), "uploaded": True, "file": "demo.zip"})
    s.digest.started_at = now - timedelta(days=2, hours=5)


async def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="jarvis-demo-"))
    settings = load_settings(ROOT / "config.toml")
    settings = settings.model_copy(update={"app": settings.app.model_copy(update={"data_dir": str(tmp)})})
    s = build_services(settings, NoModel(), Quiet())
    seed(s)
    for text in ["☀️ Sat 12 Dec\nToday:\n• 10:00–11:00 Lab meeting [study] @ Room 301\nOpen tasks: 3 · Spend: $3.55 of $100.00",
                 "📋 #1 queued for research: Novelty check: layout-preserving PPTX translation\nsonnet-5-5 · est $0.19",
                 "❓ #3 Which day is your exam?\n(Reply to this message to answer.)"]:
        await s.ctx.notifier.send(text)
    await s.boss.forget(1)
    auth = WebAuth(s.db, KV(s.db), Quiet(), 14)
    app = create_app(s, auth)

    async def demo_login(request):
        token = secrets.token_urlsafe(32)
        s.db.execute("INSERT INTO web_sessions (token_hash, created_at, expires_at, last_seen) VALUES (?,?,?,?)",
                     (hashlib.sha256(token.encode()).hexdigest(), iso(utcnow()), iso(utcnow() + timedelta(days=1)), iso(utcnow())))
        page = request.query.get("to", "hud")
        response = web.HTTPFound("/#/" + (page if re.fullmatch(r"[a-z0-9/]{1,30}", page) else "hud"))
        response.set_cookie(COOKIE, token, httponly=True, samesite="Strict", path="/")
        raise response

    app.router.add_get("/demo-login", demo_login)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()
    print(f"Dashboard demo: http://127.0.0.1:{PORT}/demo-login  (Ctrl+C to stop)")
    await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
