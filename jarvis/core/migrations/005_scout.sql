-- Phase 4: research scout watch topics and papers already reported.

CREATE TABLE scout_topics (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    query      TEXT    NOT NULL,
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT    NOT NULL
);

CREATE TABLE scout_seen (
    topic_id   INTEGER NOT NULL REFERENCES scout_topics(id) ON DELETE CASCADE,
    paper_key  TEXT    NOT NULL,
    title      TEXT    NOT NULL,
    url        TEXT    NOT NULL DEFAULT '',
    paper_date TEXT    NOT NULL DEFAULT '',
    seen_at    TEXT    NOT NULL,
    PRIMARY KEY (topic_id, paper_key)
);
