-- Web dashboard: everything JARVIS tells the owner, and login sessions.

CREATE TABLE feed (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    text        TEXT    NOT NULL,
    buttons     TEXT    NOT NULL DEFAULT '[]',
    telegram_id INTEGER,
    created_at  TEXT    NOT NULL
);

CREATE TABLE web_sessions (
    token_hash TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen  TEXT NOT NULL
);
