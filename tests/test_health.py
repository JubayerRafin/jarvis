"""Heartbeat, unexpected-restart marker, and the 5-minute health check."""

import json
import sys
from datetime import timedelta

import httpx
import pytest

from jarvis.config import Secrets
from jarvis.health.check import run_checks, run_health
from jarvis.health.watchdog import Heartbeat, end_run, sd_notify, start_run
from jarvis.timeutil import iso
from pydantic import SecretStr

TOKEN = "123456789:" + "A" * 35


class Telegram:
    """Fake Telegram Bot API and ping endpoint."""

    def __init__(self, up=True):
        self.up = up
        self.sent, self.pings = [], 0

    def handle(self, request):
        if request.url.host == "ping.example":
            self.pings += 1
            return httpx.Response(200)
        if not self.up:
            raise httpx.ConnectError("down")
        if request.url.path.endswith("/getMe"):
            return httpx.Response(200, json={"ok": True})
        if request.url.path.endswith("/sendMessage"):
            self.sent.append(json.loads(request.content)["text"])
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.handle))


SECRETS = Secrets(anthropic_api_key=None, telegram_bot_token=SecretStr(TOKEN), telegram_allowed_chat_id=42)


def beat(settings, clock, age_s=0):
    settings.data_path.mkdir(parents=True, exist_ok=True)
    (settings.data_path / "heartbeat.json").write_text(
        json.dumps({"at": iso(clock() - timedelta(seconds=age_s)), "pid": 1}), encoding="utf-8")


def active(_):
    return "active"


@pytest.fixture(autouse=True)
def ignore_host_disk(settings):
    """The host's real disk usage must not decide test results."""
    settings.health.disk_warn_percent = 100


def test_checks(settings, clock):
    tg = Telegram()
    report = run_checks(settings, SECRETS, tg.client(), now=clock, service=active)
    assert "no heartbeat yet" in report.problems[0]
    beat(settings, clock, age_s=40)
    report = run_checks(settings, SECRETS, tg.client(), now=clock, service=active)
    assert report.ok and "heartbeat 40s ago" in report.info
    beat(settings, clock, age_s=900)
    assert any("stuck" in p for p in run_checks(settings, SECRETS, tg.client(), now=clock, service=active).problems)
    beat(settings, clock)
    failed = run_checks(settings, SECRETS, tg.client(), now=clock, service=lambda _: "failed")
    assert "service jarvis is failed (sudo systemctl restart jarvis)" in failed.problems
    down = run_checks(settings, SECRETS, Telegram(up=False).client(), now=clock, service=active)
    assert any("Telegram unreachable" in p for p in down.problems)
    settings.health.disk_warn_percent = 0.001
    assert any("disk" in p for p in run_checks(settings, SECRETS, tg.client(), now=clock, service=active).problems)


def test_stale_backup_is_a_problem(settings, clock):
    beat(settings, clock)
    daily = settings.data_path / "backups" / "daily"
    daily.mkdir(parents=True)
    old = daily / "jarvis-2026-12-01.zip"
    old.write_bytes(b"x")
    import os
    stamp = (clock() - timedelta(hours=40)).timestamp()
    os.utime(old, (stamp, stamp))
    report = run_checks(settings, SECRETS, Telegram().client(), now=clock, service=active)
    assert any("40 hours old" in p for p in report.problems)


def test_alerts_once_repeat_hourly_and_recover(settings, clock):
    tg = Telegram()
    client = tg.client()
    assert run_health(settings, SECRETS, client=client, now=clock, service=lambda _: "failed") == 1
    assert len(tg.sent) == 1 and tg.sent[0].startswith("🚨 JARVIS health problem")
    clock.advance(minutes=5)
    run_health(settings, SECRETS, client=client, now=clock, service=lambda _: "failed")
    assert len(tg.sent) == 1                                  # not repeated within the hour
    clock.advance(minutes=60)
    run_health(settings, SECRETS, client=client, now=clock, service=lambda _: "failed")
    assert len(tg.sent) == 2
    beat(settings, clock)
    settings.health.ping_url = "https://ping.example/abc"
    assert run_health(settings, SECRETS, client=client, now=clock, service=active) == 0
    assert tg.sent[-1].startswith("✅ JARVIS recovered") and tg.pings == 1
    clock.advance(minutes=5)
    beat(settings, clock)
    run_health(settings, SECRETS, client=client, now=clock, service=active)
    assert len(tg.sent) == 3 and tg.pings == 2               # healthy: no message, just the ping


def test_heartbeat_and_restart_marker(settings, clock, monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert sd_notify("READY=1") is False                     # outside systemd: skipped
    healthy = {"ok": True}
    hb = Heartbeat(settings.data_path, 30, lambda: healthy["ok"], clock)
    settings.data_path.mkdir(parents=True, exist_ok=True)
    assert hb.beat() and json.loads(hb.path.read_text())["at"] == iso(clock())
    healthy["ok"] = False
    clock.advance(minutes=1)
    assert not hb.beat() and json.loads(hb.path.read_text())["at"] != iso(clock())
    assert start_run(settings.data_path) is False            # first start
    assert start_run(settings.data_path) is True             # previous run never ended cleanly
    end_run(settings.data_path)
    assert start_run(settings.data_path) is False


@pytest.mark.skipif(sys.platform == "win32", reason="systemd notify sockets are Linux-only")
def test_sd_notify_reaches_socket(tmp_path, monkeypatch):
    import socket
    path = str(tmp_path / "notify.sock")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    server.bind(path)
    monkeypatch.setenv("NOTIFY_SOCKET", path)
    assert sd_notify("WATCHDOG=1")
    assert server.recv(64) == b"WATCHDOG=1"
    server.close()
