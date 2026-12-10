"""Weekly cost digest and the /health summary."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

from ..boss.reports import usd
from ..core.budget import BudgetGate
from ..core.router import short_model
from ..core.scheduler import Scheduler
from ..schedule.timeparse import fmt_local
from ..timeutil import iso, utcnow
from ..workers.base import WorkerContext
from .backup import BackupManager


class Digest:
    def __init__(self, ctx: WorkerContext, budget: BudgetGate, backups: BackupManager, scheduler: Scheduler,
                 now: Callable[[], datetime] = utcnow) -> None:
        self.ctx = ctx
        self.budget = budget
        self.backups = backups
        self.scheduler = scheduler
        self._now = now
        self.started_at: datetime | None = None

    def _week_rows(self, since: str):
        db = self.ctx.queue.db
        total = db.query_one("SELECT COALESCE(SUM(cost_usd), 0) AS c FROM llm_calls WHERE created_at >= ?",
                             (since,))["c"]
        top = db.query(
            "SELECT t.id, t.title, SUM(c.cost_usd) AS cost FROM llm_calls c JOIN tasks t ON t.id = c.task_id"
            " WHERE c.created_at >= ? GROUP BY t.id ORDER BY cost DESC LIMIT 3", (since,))
        counts = {r["status"]: r["n"] for r in db.query(
            "SELECT status, COUNT(*) AS n FROM tasks WHERE updated_at >= ? GROUP BY status", (since,))}
        return float(total), top, counts

    def text(self) -> str:
        tz = self.ctx.settings.tz
        now = self._now()
        start = now - timedelta(days=7)
        week, top, counts = self._week_rows(iso(start))
        b = self.budget.breakdown()
        forecast = self.budget.forecast()
        cap, spent = b["cap"], b["spent"]
        s, e = start.astimezone(tz), now.astimezone(tz)
        lines = [f"📊 Weekly digest · {s.day} {s:%b}–{e.day} {e:%b}",
                 f"This week {usd(week)} · Month {usd(spent)} of {usd(cap)} ({spent / cap * 100:.0f}%) · "
                 f"forecast {usd(forecast)}"]
        if forecast > cap:
            lines.append("⚠️ At this pace the month would pass the cap. Non-essential work stops before it does.")
        elif forecast > 0.9 * cap:
            lines.append("⚠️ Forecast is above 90% of the cap.")
        if b["by_agent"]:
            lines.append("By agent (month): " + ", ".join(
                f"{r['name']} {usd(r['cost'])}" + (f"/{usd(r['cap'])}" if r.get("cap") else "") for r in b["by_agent"]))
        if b["by_model"]:
            lines.append("By model (month): " + ", ".join(
                f"{short_model(r['name'])} {usd(r['cost'])}" for r in b["by_model"]))
        if top:
            lines.append("Costliest tasks this week: " + "; ".join(
                f"#{r['id']} {r['title'][:40]} {usd(r['cost'])}" for r in top))
        if counts:
            lines.append("Tasks this week: " + ", ".join(f"{n} {status}" for status, n in sorted(counts.items())))
        lines.append(self.backup_line())
        return "\n".join(lines)

    def backup_line(self) -> str:
        kv = self.backups.kv
        last, test = kv.get("health.last_backup"), kv.get("health.last_restore_test")
        if not last:
            return "Backups: none yet"
        line = f"Backups: last {last['at'][:16].replace('T', ' ')} UTC"
        line += " · GitHub copy ✓" if last.get("uploaded") else (" · ⚠️ GitHub copy failed" if last.get("error") else " · local only")
        if test:
            line += f" · restore test {test['at'][:10]} {'✓' if test['ok'] else '❌'}"
        return line

    def health_text(self) -> str:
        import shutil
        s = self.ctx.settings
        tz = s.tz
        lines = ["🩺 JARVIS health"]
        if self.started_at:
            up = self._now() - self.started_at
            lines.append(f"Up {up.days}d {up.seconds // 3600}h {(up.seconds % 3600) // 60}m")
        db_file = s.db_path
        if db_file.exists():
            lines.append(f"Database {db_file.stat().st_size / 1024:.0f} KB")
        target = s.data_path if s.data_path.exists() else s.base_dir
        usage = shutil.disk_usage(target)
        lines.append(f"Disk {usage.used / usage.total * 100:.0f}% used, {usage.free / 1e9:.1f} GB free")
        lines.append(self.backup_line())
        for kind, label in (("briefing", "Next briefing"), ("backup", "Next backup"), ("digest", "Next digest check")):
            jobs = self.scheduler.pending(kind)
            if jobs:
                lines.append(f"{label}: {fmt_local(jobs[0].run_at_dt, tz)}")
        pending = len(self.ctx.approvals.pending())
        open_tasks = len(self.ctx.queue.list(["queued", "running", "needs_input", "awaiting_approval",
                                              "blocked_budget"], limit=100))
        lines.append(f"Open tasks {open_tasks} · approvals waiting {pending} · "
                     f"month {usd(self.budget.spent())} of {usd(self.budget.cap)}")
        return "\n".join(lines)


class HealthCommands:
    def __init__(self, digest: Digest, backups: BackupManager) -> None:
        self.digest = digest
        self.backups = backups

    def health(self) -> str:
        return self.digest.health_text()

    def weekly(self) -> str:
        return self.digest.text()

    async def backup_now(self) -> str:
        return (await self.backups.run()).text()

    def list(self) -> str:
        return self.backups.list()

    def restore_test(self) -> str:
        return self.backups.restore_test()[1]
