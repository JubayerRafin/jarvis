-- Phase 2: local calendar and scheduled jobs (reminders, daily briefing).

CREATE TABLE events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    title            TEXT    NOT NULL,
    kind             TEXT    NOT NULL DEFAULT 'event',
    category         TEXT    NOT NULL DEFAULT 'other',
    start_at         TEXT    NOT NULL,
    end_at           TEXT,
    all_day          INTEGER NOT NULL DEFAULT 0,
    location         TEXT    NOT NULL DEFAULT '',
    notes            TEXT    NOT NULL DEFAULT '',
    reminder_minutes INTEGER,
    status           TEXT    NOT NULL DEFAULT 'active',
    source           TEXT    NOT NULL DEFAULT 'local',
    external_id      TEXT,
    created_at       TEXT    NOT NULL,
    updated_at       TEXT    NOT NULL,
    CHECK (kind IN ('event','deadline')),
    CHECK (status IN ('active','cancelled')),
    CHECK (category IN ('project','paper','fiverr','internship','study','personal','other'))
);
CREATE INDEX idx_events_start ON events (status, start_at);

CREATE TABLE jobs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    run_at      TEXT NOT NULL,
    repeat      TEXT NOT NULL DEFAULT 'none',
    payload     TEXT NOT NULL DEFAULT '{}',
    status      TEXT NOT NULL DEFAULT 'pending',
    event_id    INTEGER REFERENCES events(id) ON DELETE CASCADE,
    last_run_at TEXT,
    last_error  TEXT,
    created_at  TEXT NOT NULL,
    CHECK (repeat IN ('none','daily')),
    CHECK (status IN ('pending','done','cancelled','failed','missed'))
);
CREATE INDEX idx_jobs_due ON jobs (status, run_at);
