-- Phase 1 schema: tasks, cost log, memory, approvals, budget alerts, plug-ins.

CREATE TABLE tasks (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    title               TEXT    NOT NULL,
    description         TEXT    NOT NULL,
    owner_agent         TEXT    NOT NULL DEFAULT 'general',
    status              TEXT    NOT NULL DEFAULT 'queued',
    priority            INTEGER NOT NULL DEFAULT 2,
    tier                TEXT    NOT NULL DEFAULT 'cheap',
    kind                TEXT    NOT NULL DEFAULT 'routine',
    essential           INTEGER NOT NULL DEFAULT 0,
    cost_approved       INTEGER NOT NULL DEFAULT 0,
    deadline            TEXT,
    estimated_cost_usd  REAL,
    cost_usd            REAL    NOT NULL DEFAULT 0,
    input_tokens        INTEGER NOT NULL DEFAULT 0,
    output_tokens       INTEGER NOT NULL DEFAULT 0,
    models_used         TEXT    NOT NULL DEFAULT '',
    question            TEXT,
    question_message_id INTEGER,
    result              TEXT,
    error               TEXT,
    attempts            INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT    NOT NULL,
    updated_at          TEXT    NOT NULL,
    started_at          TEXT,
    finished_at         TEXT,
    CHECK (status IN ('queued','running','needs_input','awaiting_approval',
                      'blocked_budget','done','failed','cancelled')),
    CHECK (priority BETWEEN 1 AND 3)
);
CREATE INDEX idx_tasks_queue ON tasks (status, priority, deadline, id);

CREATE TABLE task_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    event      TEXT    NOT NULL,
    detail     TEXT    NOT NULL DEFAULT '',
    created_at TEXT    NOT NULL
);
CREATE INDEX idx_task_events_task ON task_events (task_id);

-- One row per model call. Spend survives task deletion (SET NULL).
CREATE TABLE llm_calls (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id            INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    agent              TEXT    NOT NULL,
    purpose            TEXT    NOT NULL,
    requested_model    TEXT    NOT NULL,
    model              TEXT    NOT NULL,
    input_tokens       INTEGER NOT NULL,
    output_tokens      INTEGER NOT NULL,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
    cost_usd           REAL    NOT NULL,
    month              TEXT    NOT NULL,
    created_at         TEXT    NOT NULL
);
CREATE INDEX idx_llm_calls_month ON llm_calls (month);

CREATE TABLE notes (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    kind           TEXT NOT NULL,
    title          TEXT NOT NULL,
    body           TEXT NOT NULL,
    tags           TEXT NOT NULL DEFAULT '',
    source_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    CHECK (kind IN ('project','decision','preference','task','fact'))
);

CREATE VIRTUAL TABLE notes_fts USING fts5(
    title, body, tags, content='notes', content_rowid='id', tokenize='porter unicode61'
);
CREATE TRIGGER notes_ai AFTER INSERT ON notes BEGIN
    INSERT INTO notes_fts (rowid, title, body, tags) VALUES (new.id, new.title, new.body, new.tags);
END;
CREATE TRIGGER notes_ad AFTER DELETE ON notes BEGIN
    INSERT INTO notes_fts (notes_fts, rowid, title, body, tags)
    VALUES ('delete', old.id, old.title, old.body, old.tags);
END;
CREATE TRIGGER notes_au AFTER UPDATE ON notes BEGIN
    INSERT INTO notes_fts (notes_fts, rowid, title, body, tags)
    VALUES ('delete', old.id, old.title, old.body, old.tags);
    INSERT INTO notes_fts (rowid, title, body, tags) VALUES (new.id, new.title, new.body, new.tags);
END;

CREATE TABLE approvals (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    action       TEXT NOT NULL,
    risk         TEXT NOT NULL,
    summary      TEXT NOT NULL,
    payload      TEXT NOT NULL DEFAULT '{}',
    task_id      INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    requested_by TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',
    result       TEXT,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    decided_at   TEXT,
    executed_at  TEXT,
    CHECK (status IN ('pending','approved','rejected','expired','executing','executed','failed'))
);
CREATE INDEX idx_approvals_status ON approvals (status);

CREATE TABLE budget_alerts (
    month     TEXT NOT NULL,
    threshold REAL NOT NULL,
    sent_at   TEXT NOT NULL,
    PRIMARY KEY (month, threshold)
);

CREATE TABLE plugins (
    name              TEXT PRIMARY KEY,
    read_approved     INTEGER NOT NULL DEFAULT 0,
    write_approved    INTEGER NOT NULL DEFAULT 0,
    read_approved_at  TEXT,
    write_approved_at TEXT
);
