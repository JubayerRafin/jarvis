"""Scheduler for timed jobs (reminders, the daily briefing).

Jobs are rows in SQLite, so they survive restarts. One-off jobs always run,
even late (a late reminder beats a lost one). Daily jobs that were missed by
more than `catchup_hours` are skipped and moved to their next time.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo
from typing import Awaitable, Callable

from ..timeutil import iso, parse_iso, utcnow
from .db import Database

log = logging.getLogger(__name__)


@dataclass
class Job:
    id: int
    kind: str
    run_at: str
    repeat: str
    payload: dict
    status: str
    event_id: int | None
    last_run_at: str | None
    last_error: str | None
    created_at: str

    @classmethod
    def from_row(cls, row) -> "Job":
        data = dict(row)
        data["payload"] = json.loads(data["payload"] or "{}")
        return cls(**data)

    @property
    def run_at_dt(self) -> datetime:
        return parse_iso(self.run_at)


JobHandler = Callable[[Job, timedelta], Awaitable[None]]


class Scheduler:
    def __init__(self, db: Database, tz: tzinfo, now: Callable[[], datetime] = utcnow,
                 catchup_hours: float = 6) -> None:
        self.db = db
        self.tz = tz
        self._now = now
        self.catchup = timedelta(hours=catchup_hours)
        self._handlers: dict[str, JobHandler] = {}

    def register(self, kind: str, handler: JobHandler) -> None:
        self._handlers[kind] = handler

    # ---- create, read, cancel -------------------------------------------
    def add(self, kind: str, run_at: datetime, payload: dict | None = None, *,
            repeat: str = "none", event_id: int | None = None) -> Job:
        cur = self.db.execute(
            "INSERT INTO jobs (kind, run_at, repeat, payload, event_id, created_at) VALUES (?,?,?,?,?,?)",
            (kind, iso(run_at), repeat, json.dumps(payload or {}), event_id, iso(self._now())),
        )
        return self.get(cur.lastrowid)

    def get(self, job_id: int) -> Job | None:
        row = self.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return Job.from_row(row) if row else None

    def pending(self, kind: str | None = None, limit: int = 50) -> list[Job]:
        if kind:
            rows = self.db.query("SELECT * FROM jobs WHERE status = 'pending' AND kind = ?"
                                 " ORDER BY run_at LIMIT ?", (kind, limit))
        else:
            rows = self.db.query("SELECT * FROM jobs WHERE status = 'pending' ORDER BY run_at LIMIT ?",
                                 (limit,))
        return [Job.from_row(r) for r in rows]

    def cancel(self, job_id: int) -> bool:
        cur = self.db.execute("UPDATE jobs SET status = 'cancelled' WHERE id = ? AND status = 'pending'",
                              (job_id,))
        return cur.rowcount == 1

    def cancel_for_event(self, event_id: int) -> int:
        cur = self.db.execute("UPDATE jobs SET status = 'cancelled' WHERE event_id = ? AND status = 'pending'",
                              (event_id,))
        return cur.rowcount

    # ---- daily jobs -------------------------------------------------------
    def next_local_time(self, hour: int, minute: int, after: datetime | None = None) -> datetime:
        """Next occurrence of a local wall-clock time, strictly after `after`."""
        after = after or self._now()
        local = after.astimezone(self.tz)
        candidate = datetime.combine(local.date(), time(hour, minute), tzinfo=self.tz)
        while candidate <= local:
            candidate = datetime.combine(candidate.date() + timedelta(days=1), time(hour, minute),
                                         tzinfo=self.tz)
        return candidate

    def ensure_daily(self, kind: str, hour: int, minute: int, payload: dict | None = None) -> Job:
        """Create a daily job once. With a payload, one job per distinct payload (e.g. several daily slots)."""
        existing = [j for j in self.pending(kind) if payload is None or j.payload == payload]
        if existing:
            return existing[0]
        return self.add(kind, self.next_local_time(hour, minute), payload, repeat="daily")

    def set_daily(self, kind: str, hour: int, minute: int, payload: dict | None = None) -> Job:
        for job in self.pending(kind):
            self.cancel(job.id)
        return self.add(kind, self.next_local_time(hour, minute), payload, repeat="daily")

    def _reschedule_daily(self, job: Job) -> None:
        local = job.run_at_dt.astimezone(self.tz)
        nxt = self.next_local_time(local.hour, local.minute)
        self.db.execute("UPDATE jobs SET run_at = ?, last_run_at = ? WHERE id = ?",
                        (iso(nxt), iso(self._now()), job.id))

    # ---- running ----------------------------------------------------------
    async def run_due(self) -> int:
        """Run every due job once. Returns how many handlers ran."""
        now = self._now()
        rows = self.db.query("SELECT * FROM jobs WHERE status = 'pending' AND run_at <= ? ORDER BY run_at",
                             (iso(now),))
        ran = 0
        for job in (Job.from_row(r) for r in rows):
            late = now - job.run_at_dt
            handler = self._handlers.get(job.kind)
            if job.repeat == "daily" and late > self.catchup:
                log.info("daily job skipped after downtime", extra={"job_id": job.id, "kind": job.kind})
                self._reschedule_daily(job)
                continue
            error = None
            if handler is None:
                error = f"no handler for job kind {job.kind!r}"
            else:
                try:
                    await handler(job, late)
                    ran += 1
                except Exception as exc:
                    log.exception("job failed", extra={"job_id": job.id, "kind": job.kind})
                    error = f"{type(exc).__name__}: {exc}"[:500]
            if job.repeat == "daily":
                self._reschedule_daily(job)
                if error:
                    self.db.execute("UPDATE jobs SET last_error = ? WHERE id = ?", (error, job.id))
            else:
                self.db.execute(
                    "UPDATE jobs SET status = ?, last_run_at = ?, last_error = ? WHERE id = ?",
                    ("failed" if error else "done", iso(self._now()), error, job.id))
        return ran

    async def run_forever(self, stop: asyncio.Event, interval: float = 30) -> None:
        while not stop.is_set():
            try:
                await self.run_due()
            except Exception:
                log.exception("scheduler loop error")
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
