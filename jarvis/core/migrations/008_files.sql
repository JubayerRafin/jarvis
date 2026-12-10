-- Phase 4: files and notes sent to the bot.

CREATE TABLE files (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT    NOT NULL,
    path       TEXT    NOT NULL,
    size       INTEGER NOT NULL,
    folder     TEXT    NOT NULL DEFAULT 'other',
    tags       TEXT    NOT NULL DEFAULT '',
    caption    TEXT    NOT NULL DEFAULT '',
    text_chars INTEGER NOT NULL DEFAULT 0,
    summary    TEXT    NOT NULL DEFAULT '',
    note_id    INTEGER,
    status     TEXT    NOT NULL DEFAULT 'active',
    created_at TEXT    NOT NULL,
    CHECK (status IN ('active','deleted'))
);

CREATE VIRTUAL TABLE files_fts USING fts5(file_id UNINDEXED, name, body, tags, tokenize='porter unicode61');
