"""Heartbeat, systemd notifications and the unexpected-restart marker.

The running bot writes data/heartbeat.json and tells systemd "WATCHDOG=1"
every few seconds while Telegram polling is alive. If the process hangs and
stops doing that, systemd's WatchdogSec restarts it; if it crashes,
Restart=always does. Outside systemd (e.g. on a laptop) the notifications
are silently skipped.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
from datetime import datetime
from pathlib import Path
from typing import Callable

from ..timeutil import iso, utcnow

log = logging.getLogger(__name__)

RUNNING_FLAG = "running.flag"
HEARTBEAT_FILE = "heartbeat.json"


def sd_notify(message: str) -> bool:
    """Send a message to systemd (READY=1, WATCHDOG=1, STOPPING=1). Returns False outside systemd."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address or not hasattr(socket, "AF_UNIX"):
        return False
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(address)
            sock.sendall(message.encode())
        return True
    except OSError:
        log.warning("systemd notify failed", exc_info=True)
        return False


def start_run(data_path: Path) -> bool:
    """Mark the process as running. Returns True if the previous run did not stop cleanly."""
    data_path.mkdir(parents=True, exist_ok=True)
    flag = data_path / RUNNING_FLAG
    unclean = flag.exists()
    flag.write_text(iso(utcnow()), encoding="utf-8")
    return unclean


def end_run(data_path: Path) -> None:
    (data_path / RUNNING_FLAG).unlink(missing_ok=True)


class Heartbeat:
    def __init__(self, data_path: Path, interval: float, is_healthy: Callable[[], bool],
                 now: Callable[[], datetime] = utcnow) -> None:
        self.path = data_path / HEARTBEAT_FILE
        self.interval = interval
        self.is_healthy = is_healthy
        self._now = now
        self.started_at = now()

    def beat(self) -> bool:
        if not self.is_healthy():
            log.warning("heartbeat skipped: not healthy")
            return False
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"at": iso(self._now()), "pid": os.getpid(),
                                   "started_at": iso(self.started_at)}), encoding="utf-8")
        tmp.replace(self.path)
        sd_notify("WATCHDOG=1")
        return True

    async def run_forever(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                self.beat()
            except Exception:
                log.exception("heartbeat failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass
