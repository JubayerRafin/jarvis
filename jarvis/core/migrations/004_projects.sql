-- Phase 2: the developer team's projects and milestones.

CREATE TABLE projects (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    repo         TEXT NOT NULL,
    goal         TEXT NOT NULL,
    spec         TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'planning',
    plan_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    CHECK (status IN ('planning','plan_review','active','paused','done','cancelled'))
);

CREATE TABLE milestones (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id   INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    idx          INTEGER NOT NULL,
    title        TEXT    NOT NULL,
    description  TEXT    NOT NULL,
    role         TEXT    NOT NULL DEFAULT 'developer',
    status       TEXT    NOT NULL DEFAULT 'planned',
    attempts     INTEGER NOT NULL DEFAULT 0,
    branch       TEXT,
    base         TEXT,
    pr_number    INTEGER,
    pr_url       TEXT,
    task_id      INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    change_set   TEXT,
    review_notes TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    CHECK (role IN ('developer','docs')),
    CHECK (status IN ('planned','awaiting_start','in_progress','awaiting_pr','pr_open','needs_changes','skipped'))
);
CREATE INDEX idx_milestones_project ON milestones (project_id, idx);
