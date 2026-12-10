-- Phase 4: job and internship tracker.

CREATE TABLE job_applications (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    company           TEXT    NOT NULL,
    role              TEXT    NOT NULL,
    url               TEXT    NOT NULL DEFAULT '',
    location          TEXT    NOT NULL DEFAULT '',
    kind              TEXT    NOT NULL DEFAULT 'internship',
    status            TEXT    NOT NULL DEFAULT 'interested',
    deadline          TEXT,
    notes             TEXT    NOT NULL DEFAULT '',
    fit_score         INTEGER,
    fit_reason        TEXT    NOT NULL DEFAULT '',
    source            TEXT    NOT NULL DEFAULT 'manual',
    event_id          INTEGER REFERENCES events(id) ON DELETE SET NULL,
    created_at        TEXT    NOT NULL,
    updated_at        TEXT    NOT NULL,
    status_changed_at TEXT    NOT NULL,
    CHECK (kind IN ('internship','job','other')),
    CHECK (status IN ('suggested','interested','applying','applied','interview','offer',
                      'rejected','withdrawn','archived')),
    CHECK (fit_score IS NULL OR fit_score BETWEEN 1 AND 5)
);
CREATE INDEX idx_job_applications_status ON job_applications (status, deadline);

CREATE TABLE job_searches (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    query      TEXT    NOT NULL,
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT    NOT NULL
);

CREATE TABLE job_seen (
    search_id INTEGER NOT NULL REFERENCES job_searches(id) ON DELETE CASCADE,
    key       TEXT    NOT NULL,
    seen_at   TEXT    NOT NULL,
    PRIMARY KEY (search_id, key)
);
