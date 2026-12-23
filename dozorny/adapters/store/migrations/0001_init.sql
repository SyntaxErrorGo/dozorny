-- Первая версия схемы. Готовые файлы миграций не правим: изменение схемы это новый файл со следующим номером.

CREATE TABLE investigations (
    id                INTEGER PRIMARY KEY,
    fingerprint       TEXT NOT NULL,
    alert_name        TEXT NOT NULL,
    alert_json        TEXT NOT NULL,
    status            TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed')),
    result            TEXT,
    attempts          INTEGER NOT NULL DEFAULT 0,
    error             TEXT,
    created_at        TEXT NOT NULL,
    started_at        TEXT,
    finished_at       TEXT,
    window_start      TEXT,
    window_end        TEXT,
    playbook          TEXT,
    model             TEXT,
    prompt_version    TEXT,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    llm_seconds       REAL,
    masked            INTEGER
);
CREATE INDEX investigations_queue ON investigations (status, id);
CREATE INDEX investigations_fingerprint ON investigations (fingerprint, created_at);

CREATE TABLE evidence (
    id               INTEGER PRIMARY KEY,
    investigation_id INTEGER NOT NULL REFERENCES investigations (id) ON DELETE CASCADE,
    source           TEXT NOT NULL,
    title            TEXT NOT NULL,
    text             TEXT NOT NULL,
    stats_json       TEXT NOT NULL,
    ok               INTEGER NOT NULL
);
CREATE INDEX evidence_investigation ON evidence (investigation_id);

CREATE TABLE reports (
    investigation_id INTEGER PRIMARY KEY REFERENCES investigations (id) ON DELETE CASCADE,
    diagnosis_json   TEXT,
    text             TEXT NOT NULL
);

CREATE TABLE feedback (
    id               INTEGER PRIMARY KEY,
    investigation_id INTEGER NOT NULL REFERENCES investigations (id) ON DELETE CASCADE,
    verdict          TEXT NOT NULL CHECK (verdict IN ('correct', 'partial', 'wrong')),
    comment          TEXT NOT NULL DEFAULT '',
    author           TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL
);
CREATE INDEX feedback_investigation ON feedback (investigation_id);
