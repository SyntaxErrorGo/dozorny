-- Связи между сервисами, замеченные в логах: кто к кому не смог подключиться.
-- Копятся от расследования к расследованию и ложатся на карту системы.

CREATE TABLE links (
    source     TEXT NOT NULL,
    target     TEXT NOT NULL,
    port       TEXT NOT NULL DEFAULT '',
    example    TEXT NOT NULL DEFAULT '',
    seen       INTEGER NOT NULL DEFAULT 1,
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL,
    PRIMARY KEY (source, target)
);
