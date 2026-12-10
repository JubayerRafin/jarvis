"""The 5-minute health check, run by a systemd timer as its own process:

    python -m jarvis health

Checks the service, the bot's heartbeat, Telegram, disk space and the last
backup. Alerts the owner on Telegram when something breaks (repeated at most
every [health] alert_repeat_minutes) and once when it recovers. Restarts are
done by systemd itself (Restart=always and the watchdog). Optionally pings an
external dead-man's-switch URL so you hear about it even if the whole server
is down.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import httpx

from ..config import Secrets, Settings
from ..timeutil import iso, parse_iso, utcnow
from .watchdog import HEARTBEAT_FILE

STATE_FILE = "health_state.json"


@dataclass
class HealthReport:
    problems: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def service_state(name: str) -> str | None:
    """'active', 'failed', ... or None when not running under systemd."""
    if shutil.which("systemctl") is None:
        return None
    out = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True)
    return out.stdout.strip() or "unknown"


def telegram_ok(token: str | None, client: httpx.Client) -> str | None:
    """None if Telegram answers for this bot token, else a short problem."""
    if not token:
        return "TELEGRAM_BOT_TOKEN is not set"
    try:
        r = client.get(f"https://api.telegram.org/bot{token}/getMe", timeout=10)
        return None if r.status_code == 200 and r.json().get("ok") else f"Telegram answered {r.status_code}"
    except httpx.HTTPError as exc:
        return f"Telegram unreachable ({type(exc).__name__})"


def run_checks(settings: Settings, secrets: Secrets, client: httpx.Client, *,
               now: Callable[[], datetime] = utcnow,
               service: Callable[[str], str | None] = service_state) -> HealthReport:
    cfg, data = settings.health, settings.data_path
    report = HealthReport()

    state = service(cfg.service_name)
    if state is not None and state != "active":
        report.problems.append(f"service {cfg.service_name} is {state} (sudo systemctl restart {cfg.service_name})")

    beat_file = data / HEARTBEAT_FILE
    if beat_file.exists():
        beat = json.loads(beat_file.read_text(encoding="utf-8"))
        age = (now() - parse_iso(beat["at"])).total_seconds()
        report.info.append(f"heartbeat {age:.0f}s ago")
        if age > cfg.heartbeat_stale_seconds:
            report.problems.append(f"no heartbeat for {age / 60:.0f} min: the bot may be stuck")
    else:
        report.problems.append("no heartbeat yet: the bot has not started")

    token = secrets.telegram_bot_token.get_secret_value() if secrets.telegram_bot_token else None
    tg = telegram_ok(token, client)
    if tg:
        report.problems.append(tg)

    usage = shutil.disk_usage(data if data.exists() else settings.base_dir)
    used = usage.used / usage.total * 100
    report.info.append(f"disk {used:.0f}% used")
    if used >= cfg.disk_warn_percent:
        report.problems.append(f"disk {used:.0f}% full")

    backups = sorted((data / "backups" / "daily").glob("jarvis-*.zip"))
    if backups:
        age_h = (now().timestamp() - backups[-1].stat().st_mtime) / 3600
        report.info.append(f"last backup {age_h:.0f}h ago")
        if age_h > cfg.backup_stale_hours:
            report.problems.append(f"last backup is {age_h:.0f} hours old")
    else:
        report.info.append("no backups yet")
    return report


def send_alert(text: str, secrets: Secrets, client: httpx.Client) -> bool:
    if not secrets.telegram_bot_token or not secrets.telegram_allowed_chat_id:
        return False
    try:
        r = client.post(f"https://api.telegram.org/bot{secrets.telegram_bot_token.get_secret_value()}/sendMessage",
                        json={"chat_id": secrets.telegram_allowed_chat_id, "text": text}, timeout=10)
        return r.status_code == 200
    except httpx.HTTPError:
        return False


def run_health(settings: Settings, secrets: Secrets, *, client: httpx.Client | None = None,
               now: Callable[[], datetime] = utcnow,
               service: Callable[[str], str | None] = service_state) -> int:
    """One health check. Returns 0 if healthy, 1 if not."""
    own_client = client is None
    client = client or httpx.Client(headers={"User-Agent": "jarvis-health"})
    try:
        report = run_checks(settings, secrets, client, now=now, service=service)
        state_path = settings.data_path / STATE_FILE
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"ok": True}
        repeat = settings.health.alert_repeat_minutes * 60
        last_alert = parse_iso(state["last_alert"]) if state.get("last_alert") else None
        message = None
        if not report.ok:
            if state.get("ok", True) or last_alert is None or (now() - last_alert).total_seconds() >= repeat:
                message = "🚨 JARVIS health problem:\n" + "\n".join(f"• {p}" for p in report.problems)
        elif not state.get("ok", True):
            message = "✅ JARVIS recovered. " + ", ".join(report.info)
        if message and send_alert(message, secrets, client):
            state["last_alert"] = iso(now())
        state["ok"] = report.ok
        state["checked_at"] = iso(now())
        state["problems"] = report.problems
        settings.data_path.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state), encoding="utf-8")
        if report.ok and settings.health.ping_url:
            try:
                client.get(settings.health.ping_url, timeout=10)
            except httpx.HTTPError:
                pass
        print(("OK: " if report.ok else "PROBLEM: ") + "; ".join(report.problems or report.info))
        return 0 if report.ok else 1
    finally:
        if own_client:
            client.close()
