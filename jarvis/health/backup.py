"""Nightly backups, rotation, restore tests and the off-server GitHub copy.

A backup is one zip: a consistent snapshot of the database (tasks, memory,
approvals, costs, calendar, drafts, projects), config.toml and a manifest.
Secrets are never included: they live only in the environment file. The code
itself is already backed up as the git repository on GitHub.

Local copies: 7 daily and 4 weekly by default, older ones removed as the
owner's retention policy says. Off-server: the newest copies are committed
to a backups branch of a PRIVATE GitHub repo, if [backup] github_repo is set
and GitHub write access is approved. History there keeps every old copy.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from ..config import Settings
from ..core.db import MIGRATIONS_DIR, Database
from ..core.kv import KV
from ..github.plugin import GitHubService
from ..plugins.registry import PluginRegistry
from ..timeutil import iso, parse_iso, utcnow

log = logging.getLogger(__name__)

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass
class BackupResult:
    daily: Path
    weekly: Path | None
    size: int
    uploaded: str | None = None
    upload_error: str | None = None

    def text(self) -> str:
        line = f"💾 Backup {self.daily.name} ({self.size / 1024:.0f} KB)"
        if self.weekly:
            line += f", weekly copy {self.weekly.name}"
        if self.uploaded:
            line += f" · copied to GitHub ({self.uploaded})"
        elif self.upload_error:
            line += f" · ⚠️ GitHub copy failed: {self.upload_error}"
        return line


class BackupManager:
    def __init__(self, settings: Settings, db: Database, kv: KV, github: GitHubService,
                 plugins: PluginRegistry, now: Callable[[], datetime] = utcnow) -> None:
        self.settings = settings
        self.cfg = settings.backup
        self.db = db
        self.kv = kv
        self.github = github
        self.plugins = plugins
        self._now = now
        self.root = settings.data_path / "backups"

    def _schema_version(self) -> int:
        row = self.db.query_one("SELECT MAX(version) AS v FROM schema_migrations")
        return int(row["v"] or 0)

    def _make_zip(self, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "jarvis.db"
            self.db.backup_to(snap)
            manifest = {"created_at": iso(self._now()), "schema_version": self._schema_version(),
                        "contains": ["jarvis.db", "config.toml"], "secrets": "not included"}
            partial = target.with_suffix(".partial")
            with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.write(snap, "jarvis.db")
                config = self.settings.base_dir / "config.toml"
                if config.exists():
                    zf.write(config, "config.toml")
                zf.writestr("manifest.json", json.dumps(manifest, indent=2))
            partial.replace(target)

    @staticmethod
    def _rotate(folder: Path, keep: int) -> None:
        files = sorted(folder.glob("jarvis-*.zip"))
        for old in files[:-keep] if keep else files:
            old.unlink()

    async def run(self) -> BackupResult:
        local = self._now().astimezone(self.settings.tz)
        daily = self.root / "daily" / f"jarvis-{local:%Y-%m-%d}.zip"
        self._make_zip(daily)
        weekly = None
        iso_year, iso_week, _ = local.isocalendar()
        if self.cfg.keep_weekly:
            weekly = self.root / "weekly" / f"jarvis-{iso_year}-W{iso_week:02d}.zip"
            weekly.parent.mkdir(parents=True, exist_ok=True)
            weekly.write_bytes(daily.read_bytes())    # the newest copy of the week wins
        self._rotate(daily.parent, self.cfg.keep_daily)
        if weekly:
            self._rotate(weekly.parent, self.cfg.keep_weekly)
        result = BackupResult(daily, weekly, daily.stat().st_size)

        if self.cfg.github_repo:
            try:
                result.uploaded = await self._upload(daily, local, iso_week)
            except Exception as exc:
                log.warning("backup upload failed", exc_info=True)
                result.upload_error = str(exc)[:200]
        self.kv.set("health.last_backup", {"at": iso(self._now()), "file": daily.name, "size": result.size,
                                           "uploaded": bool(result.uploaded), "error": result.upload_error})
        log.info("backup done", extra={"file": daily.name, "size": result.size, "uploaded": bool(result.uploaded)})
        return result

    async def _upload(self, daily: Path, local: datetime, iso_week: int) -> str:
        if not self.plugins.is_approved("github", "write"):
            raise RuntimeError("GitHub write access is not approved (/plugin_approve github write)")
        data = daily.read_bytes()
        files = {f"daily/{WEEKDAYS[local.weekday()]}.zip": data, "latest.zip": data}
        if self.cfg.keep_weekly:
            files[f"weekly/week-{iso_week % self.cfg.keep_weekly}.zip"] = data
        sha = await self.github.client().commit_to_backup_branch(
            self.cfg.github_repo, self.cfg.github_branch, files, f"Backup {local:%Y-%m-%d %H:%M}")
        return sha[:10]

    def list(self) -> str:
        lines = []
        for kind in ("daily", "weekly"):
            files = sorted((self.root / kind).glob("jarvis-*.zip"), reverse=True)
            if files:
                lines.append(f"{kind.title()}: " + ", ".join(f"{f.stem.removeprefix('jarvis-')}" for f in files))
        last = self.kv.get("health.last_backup")
        if last:
            lines.append(f"Last: {last['at'][:16].replace('T', ' ')} UTC · "
                         f"{'copied to GitHub' if last.get('uploaded') else 'local only'}")
        test = self.kv.get("health.last_restore_test")
        if test:
            lines.append(f"Restore test: {test['at'][:10]} {'passed' if test['ok'] else 'FAILED'}")
        return "\n".join(lines) or "No backups yet. Run one with /backup_now."

    def newest(self) -> Path | None:
        files = sorted((self.root / "daily").glob("jarvis-*.zip"))
        return files[-1] if files else None

    def restore_test(self) -> tuple[bool, str]:
        """Open the newest backup in a temporary folder and check it. The live
        database is never touched."""
        newest = self.newest()
        if newest is None:
            return False, "No backup to test yet."
        expected = max(int(f.name.split("_", 1)[0]) for f in MIGRATIONS_DIR.glob("*.sql"))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with zipfile.ZipFile(newest) as zf:
                    zf.extractall(tmp)
                conn = sqlite3.connect(Path(tmp) / "jarvis.db")
                try:
                    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                    version = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
                    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                              for t in ("tasks", "notes", "llm_calls", "events")}
                finally:
                    conn.close()
                has_config = (Path(tmp) / "config.toml").exists()
        except Exception as exc:
            ok, msg = False, f"❌ Restore test failed for {newest.name}: {type(exc).__name__}: {exc}"
        else:
            ok = integrity == "ok" and version == expected and has_config
            detail = (f"{counts['tasks']} tasks, {counts['notes']} notes, {counts['events']} events, "
                      f"{counts['llm_calls']} cost records")
            msg = (f"✅ Restore test passed: {newest.name} opens cleanly ({detail})." if ok else
                   f"❌ Restore test failed for {newest.name}: integrity={integrity}, schema {version}/{expected}, "
                   f"config {'present' if has_config else 'missing'}.")
        self.kv.set("health.last_restore_test", {"at": iso(self._now()), "ok": ok, "file": newest.name})
        return ok, msg

    def restore_test_due(self) -> bool:
        last = self.kv.get("health.last_restore_test")
        if not last:
            return True
        return (self._now() - parse_iso(last["at"])).days >= self.cfg.restore_test_days
