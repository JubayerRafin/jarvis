"""Jobs, saved searches and already-seen postings in SQLite."""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Callable

from ..core.db import Database
from ..timeutil import iso, utcnow

STATUSES = ("suggested", "interested", "applying", "applied", "interview", "offer",
            "rejected", "withdrawn", "archived")
KINDS = ("internship", "job", "other")
# Deadline reminders only make sense before you have applied.
REMIND_STATUSES = ("interested", "applying")
CLOSED = ("rejected", "withdrawn", "archived")


@dataclass
class Job:
    id: int
    company: str
    role: str
    url: str
    location: str
    kind: str
    status: str
    deadline: str | None
    notes: str
    fit_score: int | None
    fit_reason: str
    source: str
    event_id: int | None
    created_at: str
    updated_at: str
    status_changed_at: str


@dataclass
class Search:
    id: int
    query: str


def posting_key(url: str, company: str, role: str) -> str:
    if url.strip():
        return re.sub(r"[?#].*$", "", url.strip().lower()).rstrip("/")
    return re.sub(r"[^a-z0-9]+", "", f"{company}|{role}".lower())


class JobStore:
    def __init__(self, db: Database, now: Callable[[], datetime] = utcnow) -> None:
        self.db = db
        self._now = now

    def _row(self, row) -> Job | None:
        return Job(**{f.name: row[f.name] for f in fields(Job)}) if row else None

    def add(self, company: str, role: str, *, url: str = "", location: str = "", kind: str = "internship",
            status: str = "interested", deadline: str | None = None, notes: str = "",
            fit_score: int | None = None, fit_reason: str = "", source: str = "manual") -> Job:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        kind = kind if kind in KINDS else "other"
        fit = int(fit_score) if fit_score else None
        if fit is not None:
            fit = max(1, min(5, fit))
        now = iso(self._now())
        cur = self.db.execute(
            "INSERT INTO job_applications (company, role, url, location, kind, status, deadline, notes, fit_score,"
            " fit_reason, source, created_at, updated_at, status_changed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (company.strip()[:120] or "Unknown company", role.strip()[:160] or "Unknown role", url.strip(),
             location.strip()[:120], kind, status, deadline, notes.strip(), fit, fit_reason.strip()[:300],
             source, now, now, now))
        return self.get(cur.lastrowid)

    def get(self, job_id: int) -> Job | None:
        return self._row(self.db.query_one("SELECT * FROM job_applications WHERE id = ?", (job_id,)))

    def find(self, url: str, company: str, role: str) -> Job | None:
        key = posting_key(url, company, role)
        for job in self.list(limit=500):
            if posting_key(job.url, job.company, job.role) == key:
                return job
        return None

    def list(self, statuses: tuple[str, ...] | list[str] | None = None, limit: int = 100) -> list[Job]:
        if statuses:
            marks = ",".join("?" * len(statuses))
            rows = self.db.query(f"SELECT * FROM job_applications WHERE status IN ({marks})"
                                 " ORDER BY deadline IS NULL, deadline, id LIMIT ?", (*statuses, limit))
        else:
            rows = self.db.query("SELECT * FROM job_applications ORDER BY id DESC LIMIT ?", (limit,))
        return [self._row(r) for r in rows]

    def update(self, job_id: int, **values) -> Job:
        if "status" in values:
            if values["status"] not in STATUSES:
                raise ValueError(f"status must be one of {', '.join(STATUSES)}")
            values["status_changed_at"] = iso(self._now())
        sets = ", ".join(f"{k} = ?" for k in values)
        self.db.execute(f"UPDATE job_applications SET {sets}, updated_at = ? WHERE id = ?",
                        (*values.values(), iso(self._now()), job_id))
        return self.get(job_id)

    # ---- saved searches for the job watch ------------------------------------
    def add_search(self, query: str) -> Search:
        cur = self.db.execute("INSERT INTO job_searches (query, created_at) VALUES (?, ?)",
                              (query.strip()[:200], iso(self._now())))
        return Search(cur.lastrowid, query.strip()[:200])

    def searches(self) -> list[Search]:
        return [Search(r["id"], r["query"]) for r in
                self.db.query("SELECT id, query FROM job_searches WHERE active = 1 ORDER BY id")]

    def stop_search(self, search_id: int) -> bool:
        return self.db.execute("UPDATE job_searches SET active = 0 WHERE id = ? AND active = 1",
                               (search_id,)).rowcount == 1

    def seen(self, search_id: int, key: str) -> bool:
        return self.db.query_one("SELECT 1 FROM job_seen WHERE search_id = ? AND key = ?",
                                 (search_id, key)) is not None

    def mark_seen(self, search_id: int, key: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO job_seen (search_id, key, seen_at) VALUES (?,?,?)",
                        (search_id, key, iso(self._now())))
