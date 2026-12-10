"""Projects and milestones in SQLite."""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Callable

from ..core.db import Database
from ..timeutil import iso, utcnow

ACTIVE = ("planning", "plan_review", "active", "paused")
FINISHED_MILESTONE = ("pr_open", "skipped")


@dataclass
class Project:
    id: int
    name: str
    repo: str
    goal: str
    spec: str
    status: str
    plan_task_id: int | None
    created_at: str
    updated_at: str


@dataclass
class Milestone:
    id: int
    project_id: int
    idx: int
    title: str
    description: str
    role: str
    status: str
    attempts: int
    branch: str | None
    base: str | None
    pr_number: int | None
    pr_url: str | None
    task_id: int | None
    change_set: str | None
    review_notes: str | None
    created_at: str
    updated_at: str

    @property
    def changes(self) -> dict:
        return json.loads(self.change_set) if self.change_set else {}


def _row(cls, row):
    return cls(**{f.name: row[f.name] for f in fields(cls)}) if row else None


class ProjectStore:
    def __init__(self, db: Database, now: Callable[[], datetime] = utcnow) -> None:
        self.db = db
        self._now = now

    # ---- projects -----------------------------------------------------------
    def create(self, name: str, repo: str, goal: str) -> Project:
        now = iso(self._now())
        cur = self.db.execute(
            "INSERT INTO projects (name, repo, goal, created_at, updated_at) VALUES (?,?,?,?,?)",
            (name[:80], repo, goal, now, now))
        return self.project(cur.lastrowid)

    def project(self, project_id: int) -> Project | None:
        return _row(Project, self.db.query_one("SELECT * FROM projects WHERE id = ?", (project_id,)))

    def active(self) -> Project | None:
        marks = ",".join("?" * len(ACTIVE))
        return _row(Project, self.db.query_one(
            f"SELECT * FROM projects WHERE status IN ({marks}) ORDER BY id DESC LIMIT 1", ACTIVE))

    def latest(self) -> Project | None:
        return _row(Project, self.db.query_one("SELECT * FROM projects ORDER BY id DESC LIMIT 1"))

    def by_plan_task(self, task_id: int) -> Project | None:
        return _row(Project, self.db.query_one("SELECT * FROM projects WHERE plan_task_id = ?", (task_id,)))

    def update(self, project_id: int, **values) -> Project:
        sets = ", ".join(f"{k} = ?" for k in values)
        self.db.execute(f"UPDATE projects SET {sets}, updated_at = ? WHERE id = ?",
                        (*values.values(), iso(self._now()), project_id))
        return self.project(project_id)

    # ---- milestones -----------------------------------------------------------
    def set_plan(self, project_id: int, spec: str, items: list[dict]) -> list[Milestone]:
        now = iso(self._now())
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM milestones WHERE project_id = ?", (project_id,))
            for i, item in enumerate(items, 1):
                role = item.get("role") if item.get("role") in ("developer", "docs") else "developer"
                conn.execute(
                    "INSERT INTO milestones (project_id, idx, title, description, role, created_at, updated_at)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (project_id, i, str(item.get("title", f"Milestone {i}"))[:120],
                     str(item.get("description", "")), role, now, now))
            conn.execute("UPDATE projects SET spec = ?, status = 'plan_review', updated_at = ? WHERE id = ?",
                         (spec, now, project_id))
        return self.milestones(project_id)

    def milestones(self, project_id: int) -> list[Milestone]:
        rows = self.db.query("SELECT * FROM milestones WHERE project_id = ? ORDER BY idx", (project_id,))
        return [_row(Milestone, r) for r in rows]

    def milestone(self, milestone_id: int) -> Milestone | None:
        return _row(Milestone, self.db.query_one("SELECT * FROM milestones WHERE id = ?", (milestone_id,)))

    def by_task(self, task_id: int) -> Milestone | None:
        return _row(Milestone, self.db.query_one("SELECT * FROM milestones WHERE task_id = ?", (task_id,)))

    def current(self, project_id: int) -> Milestone | None:
        """The first milestone that does not have a draft PR yet (and was not skipped)."""
        marks = ",".join("?" * len(FINISHED_MILESTONE))
        return _row(Milestone, self.db.query_one(
            f"SELECT * FROM milestones WHERE project_id = ? AND status NOT IN ({marks}) ORDER BY idx LIMIT 1",
            (project_id, *FINISHED_MILESTONE)))

    def previous_with_pr(self, m: Milestone) -> Milestone | None:
        return _row(Milestone, self.db.query_one(
            "SELECT * FROM milestones WHERE project_id = ? AND idx < ? AND status = 'pr_open'"
            " ORDER BY idx DESC LIMIT 1", (m.project_id, m.idx)))

    def update_milestone(self, milestone_id: int, **values) -> Milestone:
        if "change_set" in values and isinstance(values["change_set"], dict):
            values["change_set"] = json.dumps(values["change_set"])
        sets = ", ".join(f"{k} = ?" for k in values)
        self.db.execute(f"UPDATE milestones SET {sets}, updated_at = ? WHERE id = ?",
                        (*values.values(), iso(self._now()), milestone_id))
        return self.milestone(milestone_id)
