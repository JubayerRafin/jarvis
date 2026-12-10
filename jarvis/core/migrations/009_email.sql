-- Phase 4: email triage (read-only Gmail).

CREATE TABLE email_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    gmail_id    TEXT    NOT NULL UNIQUE,
    thread_id   TEXT    NOT NULL DEFAULT '',
    sender      TEXT    NOT NULL DEFAULT '',
    subject     TEXT    NOT NULL DEFAULT '',
    received_at TEXT    NOT NULL DEFAULT '',
    snippet     TEXT    NOT NULL DEFAULT '',
    category    TEXT    NOT NULL DEFAULT 'ignore',
    summary     TEXT    NOT NULL DEFAULT '',
    needs_reply INTEGER NOT NULL DEFAULT 0,
    hint        TEXT    NOT NULL DEFAULT '',
    handled     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL
);
CREATE INDEX idx_email_items_open ON email_items (handled, id);
