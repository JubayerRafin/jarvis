-- Phase 2: drafts for the owner to send themselves, and a small key-value store.

CREATE TABLE drafts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    channel    TEXT    NOT NULL DEFAULT 'fiverr',
    kind       TEXT    NOT NULL,
    title      TEXT    NOT NULL,
    recipient  TEXT    NOT NULL DEFAULT '',
    body       TEXT    NOT NULL,
    status     TEXT    NOT NULL DEFAULT 'draft',
    task_id    INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    created_at TEXT    NOT NULL,
    updated_at TEXT    NOT NULL,
    CHECK (status IN ('draft','sent','discarded'))
);
CREATE INDEX idx_drafts_recent ON drafts (channel, id);

CREATE TABLE kv (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
