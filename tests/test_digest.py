"""Weekly digest, scheduled backup and digest jobs, /health. Clock: Fri 2026-12-11 18:00 KST."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from jarvis.boss.telegram_bot import TelegramNotifier, build_application
from jarvis.core.router import TokenUsage

KST = ZoneInfo("Asia/Seoul")


def kst(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=KST).astimezone(timezone.utc)


def charge(svc, cost, agent="general", model="claude-opus-5-5", task_id=None):
    svc.budget.record_call(agent=agent, purpose="task", requested_model=model, model=model,
                           usage=TokenUsage(1000, 100), cost_usd=cost, task_id=task_id)


async def test_digest_text(services):
    t = services.queue.create("Write the TransformX related-work section", "x")
    charge(services, 0.82, task_id=t.id)
    charge(services, 0.05, agent="boss", model="claude-haiku-5-5")
    await services.backups.run()
    services.backups.restore_test()
    text = services.digest.text()
    lines = text.splitlines()
    assert lines[0] == "📊 Weekly digest · 4 Dec–11 Dec"
    assert lines[1].startswith("This week $0.87 · Month $0.87 of $100.00 (1%)")
    assert "By agent (month): general $0.82, boss $0.05" in text
    assert "By model (month): opus-5-5 $0.82, haiku-5-5 $0.05" in text
    assert "Costliest tasks this week: #1 Write the TransformX related-work sectio $0.82" in text
    assert "Backups: last 2026-12-11 09:00 UTC · local only · restore test 2026-12-11 ✓" in text


def test_digest_warns_on_high_forecast(services):
    charge(services, 60.0)
    assert "would pass the cap" in services.digest.text()


async def test_jobs_run_on_schedule(services, notifier, clock):
    services.ensure_health_jobs()
    backup = services.scheduler.pending("backup")[0]
    digest = services.scheduler.pending("digest")[0]
    assert backup.run_at_dt == kst(2026, 12, 12, 3, 0) and digest.run_at_dt == kst(2026, 12, 12, 9, 0)

    clock.now = kst(2026, 12, 12, 3, 0)          # Saturday 03:00: backup + first restore test
    await services.scheduler.run_due()
    assert (services.settings.data_path / "backups" / "daily" / "jarvis-2026-12-12.zip").exists()
    assert services.backups.kv.get("health.last_restore_test")["ok"] is True
    assert notifier.texts == []                   # success is quiet

    clock.now = kst(2026, 12, 12, 9, 0)          # Saturday: no digest
    await services.scheduler.run_due()
    assert notifier.texts == []
    clock.now = kst(2026, 12, 13, 9, 0)          # Sunday: no digest
    await services.scheduler.run_due()
    assert notifier.texts == []
    clock.now = kst(2026, 12, 14, 9, 0)          # Monday 09:00: digest
    await services.scheduler.run_due()
    assert notifier.texts[-1].startswith("📊 Weekly digest")


async def test_backup_problems_are_reported(services, notifier, clock):
    services.settings.backup.github_repo = "jarvis-backups"   # set, but write access not approved
    services.ensure_health_jobs()
    clock.now = kst(2026, 12, 12, 3, 0)
    await services.scheduler.run_due()
    assert notifier.texts[-1].startswith("⚠️ 💾 Backup") and "not approved" in notifier.texts[-1]


async def test_health_commands(services):
    services.ensure_briefing()
    services.ensure_health_jobs()
    hc = services.boss.health
    text = hc.health()
    assert text.startswith("🩺 JARVIS health") and "Backups: none yet" in text
    assert "Next briefing: Sat 12 Dec 08:00" in text and "Next backup: Sat 12 Dec 03:00" in text
    assert (await hc.backup_now()).startswith("💾 Backup jarvis-2026-12-11.zip")
    assert "Daily: 2026-12-11" in hc.list()
    assert hc.restore_test().startswith("✅ Restore test passed")
    app = build_application("123456789:" + "A" * 35, 42, services.boss, TelegramNotifier(42))
    commands = {c for g in app.handlers.values() for h in g for c in getattr(h, "commands", ())}
    assert {"health", "digest", "backup_now", "backups", "restore_test"} <= commands
